# syntax=docker/dockerfile:1
#
# The Slidev deck (slides.md) served by Slidev's dev server on port 3030.
# docker-compose.yml at the repo root builds it as the `slides` service, with
# this folder as the build context. To build and run it by hand:
#
#   docker build -t flet-slides presentation/Flet_Presentation
#   docker run --rm -p 127.0.0.1:3030:3030 flet-slides

FROM node:24-slim

WORKDIR /slides
RUN chown node:node /slides
USER node

# Dependencies first, so editing the slides doesn't reinstall them.
COPY --chown=node:node package.json package-lock.json ./
RUN --mount=type=cache,target=/home/node/.npm,uid=1000,gid=1000 \
    npm ci --no-audit --no-fund

COPY --chown=node:node . .

EXPOSE 3030

# --remote makes the dev server listen on every interface (it otherwise
# listens on localhost only, which is unreachable from outside the
# container) and enables the presenter's remote control. Compose publishes
# the port on the host's 127.0.0.1 only.
CMD ["npx", "slidev", "slides.md", "--remote", "--bind", "0.0.0.0", "--port", "3030"]
