FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /opt/stockpredict
COPY requirements.txt .
RUN python -m pip install torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
    && python -m pip install -r requirements.txt
COPY stockpredict ./stockpredict
CMD ["python", "-m", "stockpredict", "serve"]
