FROM python:3.11-slim

WORKDIR /app

# Copy everything then install (editable so 'app' is importable from /app)
COPY . .
RUN pip install --no-cache-dir -e .

EXPOSE 8000

# When it is stopped, running answers have 45 seconds to end. What is cut off then is still charged, which
# needs up to 8 seconds more, so whoever stops the container must leave it 60 before it is killed.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "45"]
