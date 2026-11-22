FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_ENV=production \
    DATABASE_URL=sqlite:////data/app.db STORAGE_DIR=/data/storage
WORKDIR /app
COPY requirements.txt requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements-web.txt
COPY pdf_merger ./pdf_merger
COPY migrations ./migrations
COPY wsgi.py docker-entrypoint.sh ./
RUN useradd --system --uid 10001 app && mkdir /data && chown app /data && chmod +x docker-entrypoint.sh
USER app
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["gunicorn", "wsgi:app", "-b", "0.0.0.0:8000", "--workers", "2", "--timeout", "120", "--access-logfile", "-"]
