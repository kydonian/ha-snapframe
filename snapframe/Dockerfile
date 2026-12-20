# Dockerfile: SnapFrame add-on image, built by the Supervisor on the HA box.
ARG BUILD_FROM
FROM ${BUILD_FROM}

RUN apk add --no-cache python3 py3-pip

COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --break-system-packages --no-cache-dir --only-binary=:all: \
        -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY rootfs /

RUN chmod a+x /usr/bin/run.sh

HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/health', timeout=5)" || exit 1

CMD [ "/usr/bin/run.sh" ]
