from .base import *  # noqa: F401,F403

DEBUG = env("DJANGO_DEBUG", default=True)  # noqa: F405

if not ALLOWED_HOSTS:  # noqa: F405
    ALLOWED_HOSTS = ["localhost", "127.0.0.1","https://wifi-sculpture-guidable.ngrok-free.dev"]

# Looser CORS defaults for local frontend dev servers when not explicitly set.
if not CORS_ALLOWED_ORIGINS:  # noqa: F405
    CORS_ALLOWED_ORIGINS = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
        "https://wifi-sculpture-guidable.ngrok-free.dev"
    ]
