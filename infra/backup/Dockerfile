# Backup job: the same PostgreSQL version as the server (pg_dump and pg_restore must not be
# older), plus boto3 for the object stores.
FROM postgres:16.6
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-boto3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backup.py test_backup.py ./
USER postgres
ENTRYPOINT ["python3", "/app/backup.py"]
CMD ["loop"]
