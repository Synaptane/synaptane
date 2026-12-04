# nginx for the all-in-one mode ("proxy" profile of compose.yaml).
# Built from the root of the repository, for the license files (files allowed:
# Dockerfile.dockerignore next to this file):
#   docker build -f deploy/nginx/Dockerfile -t synaptane-nginx:local .
FROM nginx:1.31-alpine@sha256:7fc0fb4af7bf006aeb31aea88069976060f8f0a0a86b667126742cc17f4e31ae
RUN apk add --no-cache openssl
# Licenses: Synaptane's, and the third-party notices (nginx, Alpine, OpenSSL: "nginx proxy
# image" section).
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/doc/synaptane/
COPY deploy/nginx/synaptane.conf.template /etc/synaptane/nginx.conf.template
COPY deploy/nginx/start.sh /start.sh
ENTRYPOINT ["/bin/sh", "/start.sh"]
