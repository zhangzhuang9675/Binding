FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY film_share/ /app/film_share/
COPY examples/ /app/examples/
ENTRYPOINT ["python", "-m", "film_share"]
CMD ["--help"]
