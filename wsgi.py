"""WSGI entry point for production servers like gunicorn."""

from library_tracker.web import create_app

app = create_app()
