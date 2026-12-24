# InfraPulse platform frontend: builds the React app and serves it with nginx,
# which also proxies /api to the backend on the same host.
#   docker build -f platform/frontend/Dockerfile .
FROM node:20-alpine AS build
WORKDIR /app
COPY platform/frontend/package.json platform/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY platform/frontend ./
RUN npm run build

# The editor behind Network → Network diagram (a pinned release, checked by its checksum).
FROM python:3.12-alpine AS diagram-editor
COPY platform/frontend/get_diagram_editor.py /
RUN python /get_diagram_editor.py --target /diagram-editor

FROM nginx:1.27-alpine
# PLATFORM_HTTP_PORT and PLATFORM_BACKEND_PORT are filled into the template at start.
ENV PLATFORM_HTTP_PORT=8080 PLATFORM_BACKEND_PORT=8100
COPY platform/frontend/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
COPY --from=diagram-editor /diagram-editor /usr/share/nginx/html/diagram-editor
