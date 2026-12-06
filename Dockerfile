FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY whv_bot.py .
ENV DATA_DIR=/data
CMD ["python", "whv_bot.py"]
