# docs/experiments · 离线实验页面

这里放的是从根目录移进来的单文件页面，**不参与线上服务**：

| 文件 | 说明 |
|---|---|
| `viewer.html` | 轨迹回放的单文件离线版；线上入口是 `/viewer`，模板在 `app/static/viewer.html` |
| `wb.html` | 早期工作台原型；当前线上工作台是 `/workbench`，模板在 `app/static/workbench.html` |

保留原因：

- 这两个文件是早期演示/对比版本，方便离线打开；
- 线上页面以 `app/static/` 为准，不要直接改这里的文件期待线上生效。

如果后续确认不再需要，可以整体删除；当前保留仅作历史对照。
