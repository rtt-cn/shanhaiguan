# 山海关 RTT 模块 v8

将压缩包内的 `shanhaiguan` 目录安装到 RTT 服务器的 `public` 目录。v8 包含完整地图、棋子、规则资料、程序和大厅封面。

## 安装

1. 备份服务器现有的 `public/shanhaiguan`，将新版目录放到同一位置。不要混入旧版文件。
2. 首次安装时登记标题：在 RTT 服务器根目录执行 `sqlite3 db < public/shanhaiguan/title.sql`。已有标题可以再次执行，SQL 不会重复登记。
3. 服务器需要 Node.js 18 以上、Python 3.10 以上，并允许 Node.js 使用 `worker_threads` 和启动 Python 子进程。Python 部分只用标准库，无需安装 pip 包。
4. 在 RTT 服务环境中将 `SHANHAIGUAN_PYTHON` 设为 Python 可执行文件的完整路径。未设置时使用 `python3`；Windows 应指向实际安装的 `python.exe`。
5. 重启 RTT 服务。在大厅建立“山海关”，选择“自由布阵”或“教学接战”，两名玩家分别加入顺军、吴清军。

包内已提供 `thumbnail`、`cover.1x`、`cover.2x` 的 JPG 和 PNG 文件。服务器使用自己的封面处理流程时，可以沿用该流程。

## 平台接口

`rules.js` 导出 `roles`、`scenarios`、`default_scenario`、`setup`、`action`、`view`、`query`、`finish` 和 `resign`。RTT 原生认输使用 `finish` 回调。

`play.html` 加载服务器自己的 `/common/client.js`、`/common/client.css` 和字体。模块没有附带或覆盖这些公用文件。账号、对局房间、大厅、聊天、笔记、数据库、历史快照和回放入口由 RTT 管理。

前端以 `command` 动词、`execute` 名词发送 `{cmd,args}`。查询采用 `inspect:<序号>:<单位编号>` 和 `deploy-preview:<序号>`；序号用于忽略过时回复。观战席和历史局面没有操作权限。

模块自己处理地图平移和缩放，公用客户端继续处理通信、菜单和日志。中文站的 `/pre/`、`/ga/` 前缀应沿用站点已有的 `SITE_PREFIX` 和资源地址处理方式；包内没有写死中文站域名。

## 回放

RTT 回放会在浏览器中重新执行行动。`rtt/replay-kernel.js` 因而在回放页面加载包内的 Pyodide 0.27.7，并执行与服务器相同的 Python 规则程序及资料。正常对弈不加载这个运行库。

运行库文件已随模块提供，回放不依赖外部 CDN。许可证位于 `rtt/pyodide/LICENSE`，官方源代码为 https://github.com/pyodide/pyodide/tree/0.27.7 。

## v8 修订

- 恢复 RTT 公共菜单、玩家栏和日志，修正菜单被模块控件遮挡的问题；增加可直接点击的“大厅”入口。
- 接通原生认输、终局结果和浏览器回放；历史局面只供查看。
- 为聊天、日志和回放按钮补充中文名称，回放按钮支持键盘操作。
- 手机切换到“部队”或“行动”面板时，隐藏被覆盖的地图控件；打开玩家日志后可再次收起。
- 将近战、退却、再动、干扰和回合结算等记录改为中文说明。

地图、棋子、单位数值和 `engine` 中的战斗规则没有改动。本次 `bridge.py` 的修改仅涉及日志文字。

## 核验范围

本地使用现行 RTT 完整服务器，源码版本 `19c7894e91874fc259a88313dfd6ab7872abeb83`。实测过程、局面记录和文件校验见包内《平台核验报告.md》及交付目录中的核验文件。

已在本地检查大厅、加入席位、开局、公共菜单、笔记、聊天、日志、认输、小对局回放及基本战斗流程。中文站实际服务器上的安装尚需维护者完成；手机检查采用窄屏浏览器。按本次要求不进行长对局卡顿和长回放性能测试。
