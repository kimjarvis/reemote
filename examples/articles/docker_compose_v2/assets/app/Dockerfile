FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app_runtime.py .
USER 10001:10001
EXPOSE 8000
CMD ["python", "app_runtime.py"]
