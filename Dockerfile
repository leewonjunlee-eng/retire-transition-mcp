FROM python:3.12-slim
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY rules.py server.py test_rules.py ./
RUN python test_rules.py
RUN useradd -r -u 10001 app
USER app
ENV PORT=8000 PYTHONIOENCODING=utf-8
EXPOSE 8000
CMD ["python", "server.py"]
