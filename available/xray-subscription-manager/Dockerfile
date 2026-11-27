FROM python:3.14-alpine
WORKDIR /app
COPY available/xray-client/profile.py /app/profile.py
COPY available/xray-subscription-manager/src/ /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python3", "/app/main.py"]
