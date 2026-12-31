"""WSGI deployment entrypoint exposing the FastAPI application via ASGI-to-WSGI bridge."""

from app.main import app as fastapi_app
from app.wsgi import ASGIToWSGI, create_wsgi_app

application: ASGIToWSGI = create_wsgi_app(fastapi_app)
app: ASGIToWSGI = application
