# The service itself: pages, worker, gateway and relay are the same image with different commands.
# Build it from the repository's root: docker build -f service/Dockerfile -t nonslop-service .
FROM python:3.13-slim-trixie
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
ARG REQUIREMENTS=requirements.txt
COPY service/requirements.txt service/requirements-postgres.txt /tmp/
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore -r "/tmp/$REQUIREMENTS"
RUN useradd --uid 10001 --no-create-home --home-dir /tmp service && install -d -o service -g service -m 0700 /data
COPY service/nonslop_service /opt/service/nonslop_service
COPY service/config /opt/service/config
ENV PYTHONPATH=/opt/service PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
USER service
VOLUME /data
ENTRYPOINT ["python3", "-m", "nonslop_service"]
CMD ["serve"]
