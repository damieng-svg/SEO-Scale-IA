FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY seo_platform ./seo_platform
ENV DATABASE_PATH=/data/seo_platform.db
EXPOSE 8000
CMD ["python", "-m", "seo_platform", "serve"]
