FROM python:3.12-slim
WORKDIR /srv
COPY backend/requirements.txt backend/
RUN --mount=type=secret,id=ca if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; pip install --no-cache-dir -r backend/requirements.txt
COPY backend/app backend/app
COPY data/raw data/raw
RUN chmod -R a+rX /srv/backend /srv/data
USER 10001:10001
CMD ["python","-m","uvicorn","backend.app.main:app","--host","0.0.0.0","--port","8000"]
