# syntax=docker/dockerfile:1
FROM node:22.12-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine
USER root
RUN rm -f /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
COPY --from=nginx nginx.conf /etc/nginx/nginx.conf
COPY --from=nginx proxy_params.conf /etc/nginx/proxy_params.conf
USER 101
EXPOSE 8080
