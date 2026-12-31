FROM node:24-alpine AS ui
WORKDIR /ui
RUN npm install --ignore-scripts --no-audit --no-fund vue@3.5.28

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir data && chown 10001 data
COPY assets/logo.svg assets/
COPY static static
COPY --from=ui /ui/node_modules/vue/dist/vue.global.prod.js static/vue.js
COPY --from=ui /ui/node_modules/vue/LICENSE static/VUE-LICENSE
COPY main.py hub_login.py channels.py outcomes.py .
USER 10001
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8090","--no-proxy-headers","--no-access-log"]
