FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY rules.py server.py test_rules.py ./
RUN python test_rules.py
ENV PORT=8000
EXPOSE 8000
CMD ["python", "server.py"]
