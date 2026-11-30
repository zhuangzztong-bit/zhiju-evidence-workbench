FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SITE_DATA_DIR=/data
WORKDIR /app
COPY requirements.txt requirements-website.txt ./
RUN pip install --no-cache-dir -r requirements-website.txt \
    && useradd --create-home --uid 10001 website \
    && mkdir /data && chown website:website /data
COPY scripts/workbench.py scripts/check_source.py scripts/locate_quotes.py scripts/pdf_core.py scripts/parse_footnotes.py scripts/cite_style.py scripts/citation_spec.py ./scripts/
COPY specs ./specs
COPY web ./web
COPY website ./website
COPY deploy/healthcheck.py ./deploy/healthcheck.py
USER website
EXPOSE 8767
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 CMD ["python", "/app/deploy/healthcheck.py"]
CMD ["python", "-m", "website.serve", "--host", "0.0.0.0", "--port", "8767"]
