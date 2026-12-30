# syntax=docker/dockerfile:1

FROM node:22.24.0-alpine AS build

WORKDIR /app
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.31.7-alpine

# Only substitute the API upstream variable; nginx variables stay untouched.
ENV NGINX_ENVSUBST_FILTER=API_UPSTREAM

COPY apps/web/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8000
