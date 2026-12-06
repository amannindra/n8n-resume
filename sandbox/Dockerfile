FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      xvfb openbox x11vnc novnc websockify xdotool scrot chromium \
      python3 python3-pip fonts-liberation ca-certificates tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --break-system-packages pydantic requests pillow fastapi uvicorn
RUN useradd -m -u 1000 agent
COPY start.sh /usr/local/bin/start-desktop
USER agent
WORKDIR /app
ENV DISPLAY=:99
CMD ["start-desktop"]
