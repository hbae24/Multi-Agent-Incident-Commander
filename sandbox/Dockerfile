FROM python:3.12-slim
RUN pip install --no-cache-dir "psycopg[binary]>=3.2,<4"
WORKDIR /app
COPY checkout.py .
CMD ["python", "checkout.py"]
