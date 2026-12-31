"""Multi-lingual internationalization (i18n) support for English (en), French (fr), and Arabic (ar)."""

from typing import Dict, Any, Optional
from fastapi import Request

LANG_COOKIE_NAME = "safepik_lang"
DEFAULT_LANGUAGE = "en"

SUPPORTED_LANGUAGES: Dict[str, Dict[str, str]] = {
    "en": {
        "code": "en",
        "name": "English",
        "native_name": "English",
        "short": "EN",
        "dir": "ltr",
    },
    "fr": {
        "code": "fr",
        "name": "French",
        "native_name": "Français",
        "short": "FR",
        "dir": "ltr",
    },
    "ar": {
        "code": "ar",
        "name": "Arabic",
        "native_name": "العربية",
        "short": "AR",
        "dir": "rtl",
    },
}

# Comprehensive UI phrase dictionary mapped from canonical English strings to French and Arabic
UI_TRANSLATIONS: Dict[str, Dict[str, str]] = {
    "fr": {
        # Navigation & Sidebar Menus
        "Menu": "Menu",
        "PORTAL MENU": "MENU DU PORTAIL",
        "CURRENT INSTITUTION": "ÉTABLISSEMENT ACTUEL",
        "LANGUAGE": "LANGUE",
        "Language": "Langue",
        "Dashboard": "Tableau de bord",
        "Schools": "Écoles",
        "Invoices": "Factures",
        "Payments": "Paiements",
        "Settings": "Paramètres",
        "Students": "Élèves",
        "Classes & Sections": "Classes et Sections",
        "Guardians": "Tuteurs",
        "Staff": "Personnel",
        "Invoices & Billing": "Factures et Facturation",
        "Attendance": "Présence",
        "Pickup Audits": "Audits de Sortie",
        "Gate Operations": "Opérations au Portail",
        "Drop-Off Scanner": "Scanner de Dépôt",
        "Pickup Scanner": "Scanner de Sortie",
        "Arrivals": "Arrivées",
        "Pickups": "Sorties",
        "My Children": "Mes Enfants",
        "History": "Historique",
        "Account Settings": "Paramètres du Compte",
        "Sign Out": "Déconnexion",
        "Sign In": "Connexion",
        "School Admin Portal": "Portail Administrateur d'École",
        "Staff Portal": "Portail du Personnel",
        "Parent & Guardian Portal": "Portail Parents et Tuteurs",
        "Platform Administration": "Administration de la Plateforme",
        "Super Admin": "Super Administrateur",
        "School Admin": "Admin d'École",
        "Parent": "Parent",

        # Authentication / Login Page
        "Welcome to SafePik": "Bienvenue sur SafePik",
        "Every Child. Safely Accounted For.": "Chaque enfant pris en charge en toute sécurité.",
        "Authorized institutional portal for staff, parents & drop-off operations": "Portail institutionnel autorisé pour le personnel, les parents et les opérations d'accueil",
        "Switch School / Platform Sign In": "Changer d'école / Connexion plateforme",
        "Access your school's branded link?": "Accéder au lien dédié de votre école ?",
        "ENTER SCHOOL CODE": "ENTRER LE CODE DE L'ÉCOLE",
        "Go": "Aller",
        "Email Address": "Adresse E-mail",
        "Password": "Mot de passe",
        "Quick Demo Evaluation": "Évaluation Démo Rapide",
        "1-Click Autofill": "Remplissage 1-Clic",
        "End-to-end encrypted session • Argon2id verified": "Session chiffrée de bout en bout • Vérifiée par Argon2id",
        "Register Your School": "Inscrire Votre École",

        # School Admin Dashboard & Classes / Sections
        "School Admin Dashboard": "Tableau de bord Administrateur",
        "Add Student": "Ajouter un Élève",
        "Add Class": "Ajouter une Classe",
        "Add Section": "Ajouter une Section",
        "Import CSV": "Importer CSV",
        "Export CSV": "Exporter CSV",
        "Enrolled Students": "Élèves Inscrits",
        "Active Classes": "Classes Actives",
        "Arrivals Today": "Arrivées Aujourd'hui",
        "Pickups Today": "Sorties Aujourd'hui",
        "Classes & Sections": "Classes et Sections",
        "Classes & Sections Directory": "Répertoire des Classes et Sections",
        "Academic Sections": "Sections Académiques",
        "Filter Section:": "Filtrer par Section :",
        "All Classes": "Toutes les Classes",
        "Unassigned Section": "Sans Section",
        "Class Name": "Nom de la Classe",
        "Academic Section": "Section Académique",
        "Grade Level": "Niveau Scolaire",
        "Enrolled Children": "Enfants Inscrits",
        "Class Teacher": "Enseignant Principal",
        "Actions": "Actions",
        "Details": "Détails",
        "Edit": "Modifier",
        "Delete": "Supprimer",
        "Cancel": "Annuler",
        "Save Changes": "Enregistrer",
        "Assign": "Affecter",
        "Assign Classes": "Affecter des Classes",
        "Unassigned": "Non affecté",
        "None": "Aucun",
        "Live Queue": "File en Direct",
        "Class Roster View": "Voir la Liste de Classe",
        "Class Teacher Details": "Détails de l'Enseignant",
        "Enrolled Class Members": "Membres de la Classe Inscrits",
        "Live Teacher Queue": "File Enseignant en Direct",
        "Edit Class": "Modifier la Classe",
        "Add Pupil to Class": "Ajouter un Élève à la Classe",
        "View Staff Profile": "Voir le Profil du Personnel",
        "View Profile & Guardians": "Voir Profil et Tuteurs",
        "Back to Classes & Sections": "Retour aux Classes et Sections",
        "Email:": "E-mail :",
        "Phone:": "Téléphone :",
        "Account Status:": "Statut du Compte :",
        "Active": "Actif",
        "Inactive": "Inactif",

        # Reports, Staff & Parent Portals
        "Gate Attendance Reports": "Rapports de Présence au Portail",
        "On Campus": "Sur le Campus",
        "Picked Up": "Récupéré",
        "Search": "Rechercher",
        "Filter": "Filtrer",
        "Reset": "Réinitialiser",
        "Drop-Off Pass": "Laissez-passer de Dépôt",
        "Pickup Pass": "Laissez-passer de Sortie",
        "Generate Drop-Off Pass": "Générer un Pass de Dépôt",
        "Generate Pickup Pass": "Générer un Pass de Sortie",
        "Manual Entry": "Saisie Manuelle",
    },
    "ar": {
        # Navigation & Sidebar Menus
        "Menu": "القائمة",
        "PORTAL MENU": "قائمة البوابة",
        "CURRENT INSTITUTION": "المؤسسة التعليمية الحالية",
        "LANGUAGE": "اللغة",
        "Language": "اللغة",
        "Dashboard": "لوحة التحكم",
        "Schools": "المدارس",
        "Invoices": "الفواتير",
        "Payments": "المدفوعات",
        "Settings": "الإعدادات",
        "Students": "الطلاب",
        "Classes & Sections": "الفصول والأقسام",
        "Guardians": "أولياء الأمور",
        "Staff": "الموظفون",
        "Invoices & Billing": "الفواتير والاشتراكات",
        "Attendance": "الحضور والانصراف",
        "Pickup Audits": "سجلات الاستلام",
        "Gate Operations": "عمليات البوابة",
        "Drop-Off Scanner": "ماسح التوصيل الصباحي",
        "Pickup Scanner": "ماسح الاستلام",
        "Arrivals": "الوصول الصباحي",
        "Pickups": "عمليات الاستلام",
        "My Children": "أطفالي",
        "History": "السجل",
        "Account Settings": "إعدادات الحساب",
        "Sign Out": "تسجيل الخروج",
        "Sign In": "تسجيل الدخول",
        "School Admin Portal": "بوابة إدارة المدرسة",
        "Staff Portal": "بوابة الموظفين",
        "Parent & Guardian Portal": "بوابة أولياء الأمور",
        "Platform Administration": "إدارة المنصة",
        "Super Admin": "المشرف العام",
        "School Admin": "مدير المدرسة",
        "Parent": "ولي أمر",

        # Authentication / Login Page
        "Welcome to SafePik": "مرحباً بكم في SafePik",
        "Every Child. Safely Accounted For.": "كل طفل في أمان ورعاية تامة.",
        "Authorized institutional portal for staff, parents & drop-off operations": "البوابة المؤسسية المعتمدة للموظفين وأولياء الأمور وعمليات التوصيل والاستلام",
        "Switch School / Platform Sign In": "تغيير المدرسة / دخول المنصة العامة",
        "Access your school's branded link?": "الدخول عبر رابط مدرستك الخاص؟",
        "ENTER SCHOOL CODE": "أدخل رمز المدرسة",
        "Go": "انتقال",
        "Email Address": "البريد الإلكتروني",
        "Password": "كلمة المرور",
        "Quick Demo Evaluation": "تجربة سريعة للنظام",
        "1-Click Autofill": "تعبئة بضغطة واحدة",
        "End-to-end encrypted session • Argon2id verified": "جلسة مشفرة بالكامل • محمية بتقنية Argon2id",
        "Register Your School": "سجّل مدرستك الآن",

        # School Admin Dashboard & Classes / Sections
        "School Admin Dashboard": "لوحة تحكم إدارة المدرسة",
        "Add Student": "إضافة طالب",
        "Add Class": "إضافة فصل",
        "Add Section": "إضافة قسم",
        "Import CSV": "استيراد CSV",
        "Export CSV": "تصدير CSV",
        "Enrolled Students": "الطلاب المسجلون",
        "Active Classes": "الفصول النشطة",
        "Arrivals Today": "حضور اليوم",
        "Pickups Today": "الاستلام اليوم",
        "Classes & Sections Directory": "دليل الفصول والأقسام",
        "Academic Sections": "الأقسام الأكاديمية",
        "Filter Section:": "تصفية حسب القسم:",
        "All Classes": "جميع الفصول",
        "Unassigned Section": "بدون قسم",
        "Class Name": "اسم الفصل",
        "Academic Section": "القسم الأكاديمي",
        "Grade Level": "المرحلة الدراسية",
        "Enrolled Children": "الطلاب المسجلون",
        "Class Teacher": "معلم الفصل",
        "Actions": "الإجراءات",
        "Details": "التفاصيل",
        "Edit": "تعديل",
        "Delete": "حذف",
        "Cancel": "إلغاء",
        "Save Changes": "حفظ التغييرات",
        "Assign": "تعيين",
        "Assign Classes": "تعيين الفصول",
        "Unassigned": "غير معيّن",
        "None": "لا يوجد",
        "Live Queue": "قائمة الانتظار المباشرة",
        "Class Roster View": "عرض قائمة الفصل",
        "Class Teacher Details": "بيانات معلم الفصل",
        "Enrolled Class Members": "أعضاء الفصل المسجلون",
        "Live Teacher Queue": "طابور المعلم المباشر",
        "Edit Class": "تعديل الفصل",
        "Add Pupil to Class": "إضافة طالب للفصل",
        "View Staff Profile": "عرض ملف الموظف",
        "View Profile & Guardians": "عرض الملف وأولياء الأمور",
        "Back to Classes & Sections": "العودة إلى الفصول والأقسام",
        "Email:": "البريد الإلكتروني:",
        "Phone:": "الهاتف:",
        "Account Status:": "حالة الحساب:",
        "Active": "نشط",
        "Inactive": "غير نشط",

        # Reports, Staff & Parent Portals
        "Gate Attendance Reports": "تقارير الحضور عند البوابة",
        "On Campus": "داخل المدرسة",
        "Picked Up": "تم الاستلام",
        "Search": "بحث",
        "Filter": "تصفية",
        "Reset": "إعادة تعيين",
        "Drop-Off Pass": "تصريح توصيل صباحي",
        "Pickup Pass": "تصريح استلام",
        "Generate Drop-Off Pass": "إنشاء تصريح توصيل",
        "Generate Pickup Pass": "إنشاء تصريح استلام",
        "Manual Entry": "إدخال يدوي",
    }
}


def normalize_lang(lang: Optional[str]) -> str:
    """Normalize a language code to one of 'en', 'fr', or 'ar'."""
    if not lang or not isinstance(lang, str):
        return DEFAULT_LANGUAGE
    clean = lang.strip().lower()[:2]
    if clean in SUPPORTED_LANGUAGES:
        return clean
    return DEFAULT_LANGUAGE


def get_request_lang(request: Optional[Request]) -> str:
    """Determine active language for an HTTP request from query param or cookie (defaults to 'en')."""
    if request is None:
        return DEFAULT_LANGUAGE
    q_lang = request.query_params.get("lang")
    if q_lang and q_lang.strip().lower()[:2] in SUPPORTED_LANGUAGES:
        return q_lang.strip().lower()[:2]
    cookie_lang = request.cookies.get(LANG_COOKIE_NAME)
    if cookie_lang and cookie_lang.strip().lower()[:2] in SUPPORTED_LANGUAGES:
        return cookie_lang.strip().lower()[:2]
    return DEFAULT_LANGUAGE


def get_lang_metadata(lang: str) -> Dict[str, str]:
    """Return metadata dictionary (code, name, native_name, short, dir) for the given language."""
    norm = normalize_lang(lang)
    return SUPPORTED_LANGUAGES[norm]


def translate_text(text: str, lang: str = DEFAULT_LANGUAGE) -> str:
    """Translate an English UI string into the target language if available."""
    norm = normalize_lang(lang)
    if norm == "en" or not text:
        return text
    return UI_TRANSLATIONS.get(norm, {}).get(text, text)
