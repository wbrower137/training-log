FROM python:3.12-slim

# git + ssh push the export to the private data repo; tzdata gives local dates.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# ssh refuses to run for a user id with no account, so create one matching the
# owner of ./data on forge (set TL_UID/TL_GID in .env if yours aren't 1000).
ARG UID=1000
ARG GID=1000
RUN groupadd -g "$GID" forge 2>/dev/null || true \
 && useradd -u "$UID" -g "$GID" -M -d /tmp -s /usr/sbin/nologin forge

WORKDIR /srv
COPY forge ./forge
COPY app ./app

# Standard library only: nothing to pip install.
ENV TL_DATA=/data \
    TZ=America/Chicago \
    HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8095
CMD ["python", "-m", "forge.server"]
