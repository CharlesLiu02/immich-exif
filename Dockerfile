FROM python:3.11-slim

# Install ExifTool (system package)
RUN apt-get update && \
    apt-get install -y libimage-exiftool-perl && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY src/ ./src/

# Create directories for volumes
RUN mkdir -p /app/config /app/state /app/logs

CMD ["python", "-u", "-m", "src.main"]