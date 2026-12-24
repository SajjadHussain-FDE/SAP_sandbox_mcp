FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sap_inventory ./sap_inventory
# Inside a container the server must listen on all interfaces; publish on
# 127.0.0.1 only (see README).
ENV MCP_HOST=0.0.0.0 PYTHONUNBUFFERED=1
USER nobody
EXPOSE 8000
CMD ["python", "-m", "sap_inventory.server"]
