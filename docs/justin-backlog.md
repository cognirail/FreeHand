# justin-main 待办

## 常驻 MCP 代理退出后，沙盒内的客户端会自己再起一个

- 现象：worker 的 MCP 代理由 core 在宿主（沙盒外）拉起；代理闲置超过 `idle_s` 退出后，worker 再调 `freehand mcp call`，`PersistentClient._ensure`（`src/freehand/mcp.py`）会在沙盒内自己起一个代理。沙盒内起的代理拿不到宿主凭据、也受 srt 网络限制，调用失败或行为与宿主代理不同。
- 根因：持久模式的「找不到就自启」默认对所有调用方开启，没有「只连不起」的选项。
- 做法：登记里加一个开关（如 `spawn: false`），开启时客户端连不上就直接报错，不自启；core 给 worker 的登记都带上它。
- 完成标准：
  - 代理退出后 worker 的 `mcp call` 报明确的「代理未运行」错误，沙盒内没有新进程；
  - 不带开关的登记行为不变（上游测试全过）。
- 优先级：中。现在靠 `idle_s` 设成任务时长上限规避。
