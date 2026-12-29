# Pulla 前端

前端使用 Vue 和 Vite。先按[快速入门](../docs/QUICKSTART.md)启动 API，再运行以下命令。

```bash
cd web
npm ci
npm run dev
```

打开终端显示的本地地址。开发服务器会把 `/api` 请求转发到 `127.0.0.1:8780`。生产镜像由同一服务提供页面与 API。

第一次登录时创建管理员，可先试跑两条示范成果流（Resultflow）。个人模型、文件与对话从「我的」进入。企业模型、连接器与成果流模板由具备相应权限的管理员维护。

`npm test` 运行前端测试，`npm run build` 生成生产静态资源。
