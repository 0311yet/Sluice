# Dockerfile — 多阶段构建：前端在镜像内现场构建，避免仓库里的 frontend/dist 过期
FROM node:22-alpine AS frontend-build
WORKDIR /web
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./dist
