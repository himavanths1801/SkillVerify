# skillverify/node:1 - the JavaScript sandbox image. Packages are installed at build time; runs have no network.
FROM node:22-alpine
WORKDIR /opt/sandbox
COPY node-packages.json package.json
RUN npm install --omit=dev --no-audit --no-fund --ignore-scripts && npm cache clean --force
COPY dom-prelude.cjs /opt/sandbox/dom-prelude.cjs
ENV NODE_ENV=production HOME=/tmp
