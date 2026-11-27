FROM python:3.14-alpine
WORKDIR /app
COPY client/profile.py /app/profile.py
COPY subscription/src/ /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python3", "/app/main.py"]
