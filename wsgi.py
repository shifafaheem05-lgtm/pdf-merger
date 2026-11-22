"""Production entry point:  gunicorn wsgi:app"""
from pdf_merger.web import create_app

app = create_app()
