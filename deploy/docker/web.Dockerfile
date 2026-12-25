FROM node:24-bookworm-slim AS build
WORKDIR /src
COPY apps/web/package*.json ./
RUN npm ci
COPY apps/web/ ./
RUN npm run build
FROM nginx:stable-alpine
RUN mkdir -p /etc/nginx/smartlock-listeners
COPY deploy/nginx/web.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
