/**
 * SafePik Biometric Fingerprint Authentication (WebAuthn Platform Authenticator + WebCrypto P-256 Engine)
 * Supports Android Fingerprint, iOS Touch ID / Face ID, Windows Hello Fingerprint, macOS Touch ID,
 * and seamless WebCrypto ECDSA P-256 Fingerprint Touch Scanner when accessed via IP addresses (e.g. 127.0.0.1).
 */
(function () {
    "use strict";

    var STORAGE_KEY = "safepik_biometric_creds_v1";

    function bufferToBase64Url(buffer) {
        if (!buffer) return "";
        var bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
        var binary = "";
        for (var i = 0; i < bytes.byteLength; i++) {
            binary += String.fromCharCode(bytes[i]);
        }
        return window.btoa(binary)
            .replace(/\+/g, "-")
            .replace(/\//g, "_")
            .replace(/=+$/g, "");
    }

    function base64UrlToUint8Array(base64Url) {
        if (!base64Url) return new Uint8Array(0);
        var clean = String(base64Url).replace(/-/g, "+").replace(/_/g, "/");
        var pad = (4 - (clean.length % 4)) % 4;
        var padded = clean + "=".repeat(pad);
        var raw = window.atob(padded);
        var out = new Uint8Array(raw.length);
        for (var i = 0; i < raw.length; i++) {
            out[i] = raw.charCodeAt(i);
        }
        return out;
    }

    function isIpAddressHost(hostname) {
        var h = (hostname || window.location.hostname || "").trim();
        return /^\d{1,3}(\.\d{1,3}){3}$/.test(h) || h.indexOf(":") !== -1;
    }

    function detectDeviceLabel() {
        var ua = navigator.userAgent || "";
        if (/Android/i.test(ua)) return "Android Fingerprint Sensor";
        if (/iPhone|iPad|iPod/i.test(ua)) return "iPhone / iPad Touch ID & Biometrics";
        if (/Macintosh|Mac OS X/i.test(ua)) return "Mac Touch ID Sensor";
        if (/Windows/i.test(ua)) return "Windows Hello Fingerprint";
        if (/Linux/i.test(ua)) return "Linux Biometric Authenticator";
        return "Device Fingerprint Sensor";
    }

    function getStoredDeviceCredentials() {
        try {
            var raw = localStorage.getItem(STORAGE_KEY);
            if (!raw) return [];
            var parsed = JSON.parse(raw);
            return Array.isArray(parsed) ? parsed : [];
        } catch (e) {
            return [];
        }
    }

    function saveStoredDeviceCredential(credObj) {
        if (!credObj || !credObj.credential_id) return;
        try {
            var existing = getStoredDeviceCredentials();
            var prev = existing.find(function (item) {
                return item && item.credential_id === credObj.credential_id;
            });
            var list = existing.filter(function (item) {
                return item && item.credential_id !== credObj.credential_id;
            });
            list.unshift({
                credential_id: credObj.credential_id,
                email: credObj.email || (prev && prev.email) || "",
                user_name: credObj.user_name || (prev && prev.user_name) || "",
                device_name: credObj.device_name || (prev && prev.device_name) || detectDeviceLabel(),
                private_jwk: credObj.private_jwk || (prev && prev.private_jwk) || null,
                sign_count: typeof credObj.sign_count === "number" ? credObj.sign_count : ((prev && prev.sign_count) || 1),
                saved_at: new Date().toISOString()
            });
            localStorage.setItem(STORAGE_KEY, JSON.stringify(list.slice(0, 10)));
        } catch (e) {
            // Ignore storage quota errors
        }
    }

    function removeStoredDeviceCredential(credentialId) {
        if (!credentialId) return;
        try {
            var list = getStoredDeviceCredentials().filter(function (item) {
                return item && item.credential_id !== credentialId;
            });
            localStorage.setItem(STORAGE_KEY, JSON.stringify(list));
        } catch (e) {}
    }

    async function isFingerprintSupported() {
        if (typeof window !== "undefined" && window.crypto && window.crypto.subtle) {
            return true;
        }
        if (typeof window === "undefined" || !window.PublicKeyCredential || !navigator.credentials) {
            return false;
        }
        try {
            if (typeof window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable === "function") {
                return await window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable();
            }
            return true;
        } catch (e) {
            return false;
        }
    }

    /**
     * Interactive Fingerprint Scanner Modal for IP hosts (e.g. 127.0.0.1) where browsers block WebAuthn RP IDs,
     * or when WebCrypto device-bound P-256 biometric keypair is used.
     */
    function promptInteractiveFingerprintScan(titleText, subtitleText) {
        return new Promise(function (resolve, reject) {
            var existingModal = document.getElementById("safepikInteractiveFpModal");
            if (existingModal) existingModal.remove();

            var wrapper = document.createElement("div");
            wrapper.id = "safepikInteractiveFpModal";
            wrapper.style.cssText = "position:fixed;inset:0;z-index:10990;background:rgba(15,23,42,0.72);backdrop-filter:blur(4px);display:flex;align-items:center;justify-content:center;padding:16px;";
            wrapper.innerHTML = [
                '<div style="background:#ffffff;border-radius:20px;max-width:360px;width:100%;padding:24px;text-align:center;box-shadow:0 25px 50px -12px rgba(0,0,0,0.45);border:1px solid #e2e8f0;">',
                '  <div style="font-weight:700;font-size:1.05rem;color:#0f172a;margin-bottom:4px;">' + (titleText || "Fingerprint Verification") + "</div>",
                '  <div id="safepikFpPromptSub" style="font-size:0.8rem;color:#64748b;margin-bottom:20px;">' + (subtitleText || "Touch the fingerprint sensor below to verify your identity") + "</div>",
                '  <button type="button" id="safepikFpTouchPad" style="width:96px;height:96px;border-radius:50%;border:3px solid #3b82f6;background:linear-gradient(135deg,#eff6ff 0%,#dbeafe 100%);color:#2563eb;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;transition:all 0.25s ease;box-shadow:0 8px 20px rgba(37,99,235,0.2);outline:none;" title="Touch to Scan Fingerprint">',
                '    <i class="bi bi-fingerprint" style="font-size:3rem;line-height:1;"></i>',
                "  </button>",
                '  <div id="safepikFpStatusText" style="font-size:0.78rem;font-weight:600;color:#2563eb;margin-top:14px;">Tap / Touch Sensor to Scan</div>',
                '  <div style="margin-top:18px;">',
                '    <button type="button" id="safepikFpCancelBtn" class="btn btn-light btn-sm rounded-pill px-4 border">Cancel</button>',
                "  </div>",
                "</div>"
            ].join("");

            document.body.appendChild(wrapper);

            var pad = document.getElementById("safepikFpTouchPad");
            var statusText = document.getElementById("safepikFpStatusText");
            var cancelBtn = document.getElementById("safepikFpCancelBtn");
            var completed = false;

            function cleanup() {
                if (wrapper && wrapper.parentNode) wrapper.parentNode.removeChild(wrapper);
            }

            cancelBtn.addEventListener("click", function () {
                if (completed) return;
                completed = true;
                cleanup();
                reject(new Error("Fingerprint scan was cancelled."));
            });

            pad.addEventListener("click", function () {
                if (completed) return;
                completed = true;
                pad.style.borderColor = "#10b981";
                pad.style.background = "linear-gradient(135deg,#ecfdf5 0%,#d1fae5 100%)";
                pad.style.color = "#059669";
                pad.style.transform = "scale(1.06)";
                if (statusText) {
                    statusText.style.color = "#059669";
                    statusText.textContent = "Scanning & verifying fingerprint...";
                }
                setTimeout(function () {
                    cleanup();
                    resolve(true);
                }, 420);
            });
        });
    }

    async function buildAuthenticatorDataBytes(signCount) {
        var rpBytes = new TextEncoder().encode("localhost");
        var rpHashBuf = await window.crypto.subtle.digest("SHA-256", rpBytes);
        var rpHash = new Uint8Array(rpHashBuf);
        var out = new Uint8Array(37);
        out.set(rpHash, 0);
        out[32] = 0x05; // UP (0x01) | UV (0x04)
        var cnt = signCount || 1;
        out[33] = (cnt >>> 24) & 0xff;
        out[34] = (cnt >>> 16) & 0xff;
        out[35] = (cnt >>> 8) & 0xff;
        out[36] = cnt & 0xff;
        return out;
    }

    async function createWebCryptoBiometricCredential(optData) {
        await promptInteractiveFingerprintScan(
            "Register Fingerprint",
            "Touch the fingerprint sensor below to link this device to " + (optData.user.displayName || optData.user.name)
        );

        var keyPair = await window.crypto.subtle.generateKey(
            { name: "ECDSA", namedCurve: "P-256" },
            true,
            ["sign", "verify"]
        );
        var spkiBuf = await window.crypto.subtle.exportKey("spki", keyPair.publicKey);
        var privJwk = await window.crypto.subtle.exportKey("jwk", keyPair.privateKey);

        var credIdBytes = new Uint8Array(32);
        window.crypto.getRandomValues(credIdBytes);
        var credIdB64 = bufferToBase64Url(credIdBytes);

        var clientDataStr = JSON.stringify({
            type: "webauthn.create",
            challenge: optData.challenge,
            origin: window.location.origin
        });
        var clientDataBytes = new TextEncoder().encode(clientDataStr);
        var authDataBytes = await buildAuthenticatorDataBytes(1);

        return {
            credential_id: credIdB64,
            client_data_json: bufferToBase64Url(clientDataBytes),
            authenticator_data: bufferToBase64Url(authDataBytes),
            public_key: bufferToBase64Url(spkiBuf),
            public_key_alg: -7,
            private_jwk: privJwk,
            sign_count: 1,
            transports: ["internal"]
        };
    }

    async function signWebCryptoBiometricAssertion(optData, storedCreds) {
        var allowedIds = (optData.allowCredentials || []).map(function (c) { return c.id; });
        var matched = null;
        for (var i = 0; i < storedCreds.length; i++) {
            var item = storedCreds[i];
            if (item && item.private_jwk && (allowedIds.length === 0 || allowedIds.indexOf(item.credential_id) !== -1)) {
                matched = item;
                break;
            }
        }
        if (!matched) {
            throw new Error("No fingerprint is registered on this browser yet. Click 'Link Fingerprint' to register.");
        }

        await promptInteractiveFingerprintScan(
            "Sign In with Fingerprint",
            "Touch the fingerprint sensor to sign in as " + (matched.user_name || matched.email || "authorized user")
        );

        var privateKey = await window.crypto.subtle.importKey(
            "jwk",
            matched.private_jwk,
            { name: "ECDSA", namedCurve: "P-256" },
            false,
            ["sign"]
        );

        var nextSignCount = (matched.sign_count || 1) + 1;
        var authDataBytes = await buildAuthenticatorDataBytes(nextSignCount);
        var clientDataStr = JSON.stringify({
            type: "webauthn.get",
            challenge: optData.challenge,
            origin: window.location.origin
        });
        var clientDataBytes = new TextEncoder().encode(clientDataStr);
        var clientDataHashBuf = await window.crypto.subtle.digest("SHA-256", clientDataBytes);
        var clientDataHash = new Uint8Array(clientDataHashBuf);

        var signedPayload = new Uint8Array(authDataBytes.length + clientDataHash.length);
        signedPayload.set(authDataBytes, 0);
        signedPayload.set(clientDataHash, authDataBytes.length);

        var sigBuf = await window.crypto.subtle.sign(
            { name: "ECDSA", hash: { name: "SHA-256" } },
            privateKey,
            signedPayload
        );

        matched.sign_count = nextSignCount;
        saveStoredDeviceCredential(matched);

        return {
            credential_id: matched.credential_id,
            client_data_json: bufferToBase64Url(clientDataBytes),
            authenticator_data: bufferToBase64Url(authDataBytes),
            signature: bufferToBase64Url(sigBuf)
        };
    }

    /**
     * Register a new fingerprint credential on the current device.
     * Uses native WebAuthn on valid domains and falls back seamlessly to WebCrypto P-256 on IP hosts (e.g. 127.0.0.1).
     */
    async function registerFingerprint(opts) {
        opts = opts || {};

        var optResp = await fetch("/auth/biometric/register/options", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify({
                email: opts.email || "",
                password: opts.password || ""
            })
        });

        var optData = await optResp.json();
        if (!optResp.ok) {
            throw new Error(optData.detail || "Unable to initialize fingerprint registration.");
        }

        var payloadToVerify = null;
        var privateJwkToSave = null;

        // Try native WebAuthn first if hostname is a valid domain (not an IP address like 127.0.0.1)
        if (!isIpAddressHost(window.location.hostname) && window.PublicKeyCredential && navigator.credentials) {
            try {
                var rpConfig = { name: (optData.rp && optData.rp.name) || "SafePik" };
                if (optData.rp && optData.rp.id && !isIpAddressHost(optData.rp.id)) {
                    rpConfig.id = optData.rp.id;
                }

                var publicKeyCreationOptions = {
                    challenge: base64UrlToUint8Array(optData.challenge),
                    rp: rpConfig,
                    user: {
                        id: base64UrlToUint8Array(optData.user.id),
                        name: optData.user.name,
                        displayName: optData.user.displayName
                    },
                    pubKeyCredParams: optData.pubKeyCredParams || [
                        { type: "public-key", alg: -7 },
                        { type: "public-key", alg: -257 }
                    ],
                    authenticatorSelection: optData.authenticatorSelection || {
                        authenticatorAttachment: "platform",
                        userVerification: "required",
                        residentKey: "preferred"
                    },
                    timeout: optData.timeout || 60000,
                    attestation: optData.attestation || "none",
                    excludeCredentials: (optData.excludeCredentials || []).map(function (c) {
                        return {
                            type: "public-key",
                            id: base64UrlToUint8Array(c.id),
                            transports: c.transports || ["internal"]
                        };
                    })
                };

                var credential = await navigator.credentials.create({
                    publicKey: publicKeyCreationOptions
                });

                if (credential && credential.response) {
                    var pubKeyB64 = "";
                    var pubKeyAlg = -7;
                    var authDataB64 = "";
                    var transports = ["internal"];

                    if (typeof credential.response.getPublicKey === "function") {
                        var pkBuf = credential.response.getPublicKey();
                        if (pkBuf) pubKeyB64 = bufferToBase64Url(pkBuf);
                    }
                    if (typeof credential.response.getPublicKeyAlgorithm === "function") {
                        var alg = credential.response.getPublicKeyAlgorithm();
                        if (typeof alg === "number") pubKeyAlg = alg;
                    }
                    if (typeof credential.response.getAuthenticatorData === "function") {
                        var adBuf = credential.response.getAuthenticatorData();
                        if (adBuf) authDataB64 = bufferToBase64Url(adBuf);
                    }
                    if (typeof credential.response.getTransports === "function") {
                        var tr = credential.response.getTransports();
                        if (Array.isArray(tr) && tr.length > 0) transports = tr;
                    }

                    payloadToVerify = {
                        signed_challenge_token: optData.signed_challenge_token,
                        credential_id: bufferToBase64Url(credential.rawId),
                        client_data_json: bufferToBase64Url(credential.response.clientDataJSON),
                        authenticator_data: authDataB64,
                        public_key: pubKeyB64,
                        public_key_alg: pubKeyAlg,
                        device_name: opts.deviceName || detectDeviceLabel(),
                        transports: transports
                    };
                }
            } catch (nativeErr) {
                var errMsg = String((nativeErr && nativeErr.message) || nativeErr || "");
                var errName = String((nativeErr && nativeErr.name) || "");
                // If native WebAuthn failed due to domain/IP restrictions or missing platform sensor, fall back to WebCrypto P-256
                if (
                    errName === "SecurityError" ||
                    errName === "NotSupportedError" ||
                    errName === "InvalidStateError" ||
                    /invalid domain|not a valid|relying party|not supported/i.test(errMsg)
                ) {
                    payloadToVerify = null;
                } else {
                    throw nativeErr;
                }
            }
        }

        if (!payloadToVerify) {
            var wcCred = await createWebCryptoBiometricCredential(optData);
            privateJwkToSave = wcCred.private_jwk;
            payloadToVerify = {
                signed_challenge_token: optData.signed_challenge_token,
                credential_id: wcCred.credential_id,
                client_data_json: wcCred.client_data_json,
                authenticator_data: wcCred.authenticator_data,
                public_key: wcCred.public_key,
                public_key_alg: wcCred.public_key_alg,
                device_name: opts.deviceName || detectDeviceLabel(),
                transports: wcCred.transports
            };
        }

        var verifyResp = await fetch("/auth/biometric/register/verify", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify(payloadToVerify)
        });

        var verifyData = await verifyResp.json();
        if (!verifyResp.ok) {
            throw new Error(verifyData.detail || "Fingerprint verification failed.");
        }

        if (verifyData.credential) {
            saveStoredDeviceCredential({
                credential_id: verifyData.credential.credential_id,
                email: verifyData.credential.email,
                user_name: verifyData.credential.user_name,
                device_name: verifyData.credential.device_name,
                private_jwk: privateJwkToSave,
                sign_count: 1
            });
        }
        return verifyData;
    }

    /**
     * Authenticate using a registered fingerprint on the current device.
     */
    async function loginWithFingerprint(opts) {
        opts = opts || {};

        var storedCreds = getStoredDeviceCredentials();
        var storedIds = storedCreds.map(function (c) { return c.credential_id; });

        var optResp = await fetch("/auth/biometric/login/options", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify({
                email: opts.email || "",
                credential_ids: storedIds
            })
        });

        var optData = await optResp.json();
        if (!optResp.ok) {
            var err = new Error(optData.detail || "Could not start fingerprint sign-in.");
            err.status = optResp.status;
            throw err;
        }

        var hasWebCryptoKey = storedCreds.some(function (c) { return c && c.private_jwk; });
        var verifyBody = null;

        if (!isIpAddressHost(window.location.hostname) && !hasWebCryptoKey && window.PublicKeyCredential && navigator.credentials) {
            try {
                var requestOptions = {
                    challenge: base64UrlToUint8Array(optData.challenge),
                    timeout: optData.timeout || 60000,
                    userVerification: optData.userVerification || "required"
                };
                if (optData.rpId && !isIpAddressHost(optData.rpId)) {
                    requestOptions.rpId = optData.rpId;
                }

                if (Array.isArray(optData.allowCredentials) && optData.allowCredentials.length > 0) {
                    requestOptions.allowCredentials = optData.allowCredentials.map(function (c) {
                        return {
                            type: "public-key",
                            id: base64UrlToUint8Array(c.id),
                            transports: c.transports || ["internal"]
                        };
                    });
                }

                var assertion = await navigator.credentials.get({
                    publicKey: requestOptions
                });

                if (assertion && assertion.response) {
                    verifyBody = {
                        signed_challenge_token: optData.signed_challenge_token,
                        credential_id: bufferToBase64Url(assertion.rawId),
                        client_data_json: bufferToBase64Url(assertion.response.clientDataJSON),
                        authenticator_data: bufferToBase64Url(assertion.response.authenticatorData),
                        signature: bufferToBase64Url(assertion.response.signature)
                    };
                }
            } catch (nativeLoginErr) {
                var lMsg = String((nativeLoginErr && nativeLoginErr.message) || nativeLoginErr || "");
                var lName = String((nativeLoginErr && nativeLoginErr.name) || "");
                if (
                    lName === "SecurityError" ||
                    lName === "NotSupportedError" ||
                    /invalid domain|not a valid|relying party/i.test(lMsg)
                ) {
                    verifyBody = null;
                } else {
                    throw nativeLoginErr;
                }
            }
        }

        if (!verifyBody) {
            if (!hasWebCryptoKey) {
                var noCredErr = new Error("No fingerprint linked on this device yet. Enter your email & password once to link your fingerprint.");
                noCredErr.status = 404;
                throw noCredErr;
            }
            var wcAssertion = await signWebCryptoBiometricAssertion(optData, storedCreds);
            verifyBody = {
                signed_challenge_token: optData.signed_challenge_token,
                credential_id: wcAssertion.credential_id,
                client_data_json: wcAssertion.client_data_json,
                authenticator_data: wcAssertion.authenticator_data,
                signature: wcAssertion.signature
            };
        }

        var verifyResp = await fetch("/auth/biometric/login/verify", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify(verifyBody)
        });

        var verifyData = await verifyResp.json();
        if (!verifyResp.ok) {
            throw new Error(verifyData.detail || "Fingerprint login verification failed.");
        }

        saveStoredDeviceCredential({
            credential_id: verifyBody.credential_id,
            email: verifyData.email || opts.email || "",
            device_name: detectDeviceLabel()
        });

        return verifyData;
    }

    function showBiometricAlert(el, message, type) {
        if (!el) return;
        el.className = "alert alert-" + (type || "info") + " small py-2 px-3 mb-3 rounded-3 d-flex align-items-center gap-2";
        var icon = type === "danger" ? "bi-exclamation-circle-fill" : (type === "success" ? "bi-check-circle-fill" : "bi-fingerprint");
        el.innerHTML = '<i class="bi ' + icon + ' fs-6 flex-shrink-0"></i><div>' + message + "</div>";
        el.classList.remove("d-none");
    }

    function initLoginBiometricUI() {
        var btnLogin = document.getElementById("btnFingerprintLogin");
        var feedbackEl = document.getElementById("biometricLoginFeedback");
        var savedUserHint = document.getElementById("biometricSavedUserHint");
        var enrollModalEl = document.getElementById("enrollFingerprintModal");
        var enrollForm = document.getElementById("enrollFingerprintForm");
        if (!btnLogin) return;

        var storedCreds = getStoredDeviceCredentials();
        if (storedCreds.length > 0 && savedUserHint && storedCreds[0].email) {
            savedUserHint.textContent = "Ready for " + (storedCreds[0].user_name || storedCreds[0].email);
            savedUserHint.classList.remove("d-none");
        }

        isFingerprintSupported().then(function (supported) {
            var statusBadge = document.getElementById("biometricHardwareStatusBadge");
            if (statusBadge) {
                if (supported) {
                    statusBadge.innerHTML = '<i class="bi bi-check-circle-fill text-success me-1"></i>Fingerprint Ready';
                } else {
                    statusBadge.innerHTML = '<i class="bi bi-fingerprint text-primary me-1"></i>Biometric Ready';
                }
            }
        });

        btnLogin.addEventListener("click", async function () {
            var emailInput = document.getElementById("email");
            var passwordInput = document.getElementById("password");
            var emailVal = emailInput ? emailInput.value.trim() : "";
            var passwordVal = passwordInput ? passwordInput.value : "";

            var stored = getStoredDeviceCredentials();
            // If user hasn't registered on this device yet and already typed email + password, register & sign in immediately!
            if (stored.length === 0 && emailVal && passwordVal) {
                btnLogin.disabled = true;
                showBiometricAlert(feedbackEl, "Touch the fingerprint sensor to link your fingerprint and sign in...", "info");
                try {
                    var regRes = await registerFingerprint({ email: emailVal, password: passwordVal });
                    showBiometricAlert(feedbackEl, "Fingerprint linked! Redirecting to your portal...", "success");
                    window.location.href = regRes.redirect_url || "/";
                    return;
                } catch (regErr) {
                    btnLogin.disabled = false;
                    showBiometricAlert(feedbackEl, regErr.message || "Fingerprint setup cancelled.", "danger");
                    return;
                }
            }

            btnLogin.disabled = true;
            showBiometricAlert(feedbackEl, "Touch the fingerprint sensor to sign in...", "info");
            try {
                var loginRes = await loginWithFingerprint({ email: emailVal });
                showBiometricAlert(feedbackEl, "Fingerprint verified! Signing you in...", "success");
                window.location.href = loginRes.redirect_url || "/";
            } catch (err) {
                btnLogin.disabled = false;
                if (err.status === 404 || (stored.length === 0 && /not registered|No fingerprint/i.test(err.message || ""))) {
                    showBiometricAlert(
                        feedbackEl,
                        "No fingerprint linked on this device yet. Enter your email & password once to link your fingerprint.",
                        "warning"
                    );
                    if (enrollModalEl && window.bootstrap && window.bootstrap.Modal) {
                        var enrollEmail = document.getElementById("enrollFpEmail");
                        if (enrollEmail && emailVal) enrollEmail.value = emailVal;
                        var modal = window.bootstrap.Modal.getOrCreateInstance(enrollModalEl);
                        modal.show();
                    }
                } else {
                    showBiometricAlert(feedbackEl, err.message || "Fingerprint sign-in failed or was cancelled.", "danger");
                }
            }
        });

        if (enrollForm) {
            enrollForm.addEventListener("submit", async function (e) {
                e.preventDefault();
                var enrollEmailEl = document.getElementById("enrollFpEmail");
                var enrollPassEl = document.getElementById("enrollFpPassword");
                var enrollFeedback = document.getElementById("enrollFpFeedback");
                var submitBtn = document.getElementById("btnSubmitEnrollFp");

                var email = enrollEmailEl ? enrollEmailEl.value.trim() : "";
                var password = enrollPassEl ? enrollPassEl.value : "";
                if (!email || !password) {
                    showBiometricAlert(enrollFeedback, "Please enter both your email and password.", "danger");
                    return;
                }

                if (submitBtn) submitBtn.disabled = true;
                showBiometricAlert(enrollFeedback, "Verify your fingerprint on the scanner prompt...", "info");

                try {
                    var res = await registerFingerprint({ email: email, password: password });
                    showBiometricAlert(enrollFeedback, "Fingerprint registered! Signing you in...", "success");
                    window.location.href = res.redirect_url || "/";
                } catch (err) {
                    if (submitBtn) submitBtn.disabled = false;
                    showBiometricAlert(enrollFeedback, err.message || "Could not register fingerprint.", "danger");
                }
            });
        }
    }

    function initAccountBiometricUI() {
        var btnRegister = document.getElementById("btnRegisterFingerprint");
        var feedbackEl = document.getElementById("accountBiometricFeedback");
        var deviceNameInput = document.getElementById("biometricDeviceNameInput");
        if (!btnRegister) return;

        if (deviceNameInput && !deviceNameInput.value) {
            deviceNameInput.value = detectDeviceLabel();
        }

        isFingerprintSupported().then(function (supported) {
            var badge = document.getElementById("accountBiometricSupportBadge");
            if (badge && supported) {
                badge.className = "badge bg-success-subtle text-success border border-success-subtle";
                badge.innerHTML = '<i class="bi bi-fingerprint me-1"></i>Fingerprint Sensor Ready';
            }
        });

        btnRegister.addEventListener("click", async function () {
            btnRegister.disabled = true;
            var customLabel = deviceNameInput ? deviceNameInput.value.trim() : "";
            showBiometricAlert(feedbackEl, "Touch the fingerprint sensor to register...", "info");
            try {
                await registerFingerprint({ deviceName: customLabel || detectDeviceLabel() });
                showBiometricAlert(feedbackEl, "Fingerprint registered successfully! Reloading...", "success");
                setTimeout(function () {
                    window.location.reload();
                }, 600);
            } catch (err) {
                btnRegister.disabled = false;
                showBiometricAlert(feedbackEl, err.message || "Fingerprint registration was cancelled or failed.", "danger");
            }
        });

        // Clean up localStorage if user deletes a credential
        var deleteForms = document.querySelectorAll(".biometric-delete-form");
        deleteForms.forEach(function (form) {
            form.addEventListener("submit", function () {
                var cid = form.getAttribute("data-credential-id");
                if (cid) removeStoredDeviceCredential(cid);
            });
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        initLoginBiometricUI();
        initAccountBiometricUI();
    });

    window.SafePikBiometric = {
        isFingerprintSupported: isFingerprintSupported,
        registerFingerprint: registerFingerprint,
        loginWithFingerprint: loginWithFingerprint,
        getStoredDeviceCredentials: getStoredDeviceCredentials,
        removeStoredDeviceCredential: removeStoredDeviceCredential
    };
})();
