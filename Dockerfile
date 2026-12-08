FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
ENV BLUEFISH_DATA_DIR=/data
VOLUME ["/data"]
CMD ["python", "-m", "bluefish_agent.demo"]
