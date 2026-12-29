FROM node:20-alpine AS build

WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
# This image is for the local demo, so it offers one-click demo accounts. The public build does not.
ARG VITE_SHOW_QUICK_LOGIN="true"
ENV VITE_SHOW_QUICK_LOGIN=$VITE_SHOW_QUICK_LOGIN
RUN npm run build

FROM nginx:alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
