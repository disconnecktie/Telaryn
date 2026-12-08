# Build the independent public Cryptoquote source at a reviewed commit.
FROM node:22-alpine AS cryptoquote
RUN apk add --no-cache git
WORKDIR /cryptoquote
RUN git init && git fetch --depth=1 https://github.com/disconnecktie/Cryptoquote.git f4f858cda08f6aa895304e65bf5ecee5d1b6f282 \
    && git checkout --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "f4f858cda08f6aa895304e65bf5ecee5d1b6f282"
RUN npm ci && npm run typecheck && npm test && npm run build

# Build Telaryn once, then serve its static assets through an unprivileged gateway.
FROM node:22-alpine AS build

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend ./

ARG VITE_API_URL=/api
ARG TELARYN_BUILD=development
ENV VITE_API_URL=$VITE_API_URL
ENV TELARYN_BUILD=$TELARYN_BUILD

RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine

ENV ATLAS_BACKEND_ORIGIN=http://backend:8000 \
    NGINX_ENVSUBST_FILTER=ATLAS_BACKEND_ORIGIN

COPY frontend/nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /frontend/dist /usr/share/nginx/html

COPY --from=cryptoquote /cryptoquote/dist /usr/share/nginx/html/cryptoquote

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
