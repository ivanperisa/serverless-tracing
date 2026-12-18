# Build from the repo root so the image can include the tracing client:
#   docker build -f functions/Dockerfile --build-arg FUNCTION=order-api .
FROM python:3.13-slim
ARG FUNCTION
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY functions/requirements.txt ./
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt
COPY client ./client
RUN pip install --no-cache-dir --root-user-action=ignore './client[otel]'
COPY functions/timers.py functions/orders.py functions/${FUNCTION}/main.py ./
ENTRYPOINT ["python", "/app/main.py"]
