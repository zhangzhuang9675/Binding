FROM node:24-alpine AS frontend
WORKDIR /build/web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
COPY examples/ /build/examples/
RUN npm run build

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY film_share/ /app/film_share/
COPY examples/ /app/examples/
COPY --from=frontend /build/film_share/static/ /app/film_share/static/
EXPOSE 18679
ENTRYPOINT ["python", "-m", "film_share"]
CMD ["--help"]
