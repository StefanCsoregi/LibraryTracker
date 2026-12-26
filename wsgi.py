"""WSGI entry point for production servers like gunicorn."""

from nintendo_tracker.web import create_app

app = create_app()
