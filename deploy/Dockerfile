FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
COPY --from=docker:29.10.1-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25 \
    /usr/local/bin/docker /usr/local/bin/docker
USER 1002:1002
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1
WORKDIR /tmp
CMD ["python3", "-m", "gateway.service"]
