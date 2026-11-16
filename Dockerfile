FROM node:24-alpine AS frontend
WORKDIR /build/web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
COPY examples/ /build/examples/
RUN npm run build

FROM python:3.13-alpine
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Shanghai
WORKDIR /app
COPY requirements-engine.txt /app/requirements-engine.txt
RUN pip install --no-cache-dir -r /app/requirements-engine.txt
COPY film_share/ /app/film_share/
COPY integrations/ /app/integrations/
COPY vendor/cloud-auto-save/ /app/vendor/cloud-auto-save/
# Upstream ships musl/Python 3.13 extensions with architecture suffixes.
# Add its import alias; keep every original source/binary and license intact.
RUN python -c "import platform,shutil,pathlib; p=pathlib.Path('vendor/cloud-auto-save/plugins'); a=platform.machine(); [shutil.copy2(f,p/f.name.replace('.'+a+'.so','.so')) for f in p.glob('*.'+a+'.so')]"
COPY THIRD_PARTY_NOTICES.md /app/THIRD_PARTY_NOTICES.md
COPY vendor/README.md /app/vendor/README.md
COPY examples/ /app/examples/
COPY --from=frontend /build/film_share/static/ /app/film_share/static/
EXPOSE 18679
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18679/api/health/ready', timeout=3).close()"
ENTRYPOINT ["python", "-m", "film_share"]
CMD ["start", "--host", "0.0.0.0", "--port", "18679", "--data-dir", "/app/data"]
