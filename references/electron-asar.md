# Electron / asar 付费墙补丁通道

**版本限定**：本文件的方法对所有 Electron 应用成立；示例与偏移数字仅对 Xmind 27.1.5089.202611160719 成立，换版本必须重跑定位。

Electron 应用的正版校验在 `resources/app.asar` 里。付费逻辑是明文压缩 JS（renderer chunk + 共享 store），直接改判定函数即可。本通道是 SKILL 的 D 通道，不改 PE、不改 IL。

## 1. asar 结构（3 行公式）

```
文件头 16 字节: 4 | headerPickleSize | headerPayloadSize | jsonSize
header JSON 在 offset 16 起，长度 jsonSize
data_base = 8 + headerPickleSize
entry 绝对偏移 = data_base + entry.offset      # entry.offset 是相对 data_base 的
```

Xmind 27.1 实测：`headerPickleSize=1818892` → `data_base=1818900`；`renderer/common.js` offset `36946252` → 绝对 `38765152`，size `152506`。

**只做等长替换时**：不用重建 asar、不用改 header、不用动 integrity 字段。改完直接写回 entry 的绝对偏移，长度一字节不变，其它条目零影响。

### 读取与定位

```python
import json, struct
f = open(asar, 'rb')
_, hs, _, js = struct.unpack('<4I', f.read(16))
hdr = json.loads(f.read(js))
base = 8 + hs
```

`asar_patch.py` 封装了：`list`（列条目）、`apply`（等长写入 + 备份）、`verify`（回读 marker）、`revert`。

## 2. 先判 fuse：能不能原地改

Electron 在 exe 内埋了一段 fuse wire。哨兵固定为 ASCII：

```
dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX
```

紧跟：1 字节 version、1 字节数量、N 个 ASCII 状态字节（`'1'`=启用，`'0'`=关闭，`'r'`=removed）。V1 顺序（下标从 0 起）：

| idx | 名称 | 判读 |
|---|---|---|
| 0 | RunAsNode | `ELECTRON_RUN_AS_NODE` 是否生效 |
| 1 | EnableCookieEncryption | — |
| 2 | EnableNodeOptionsEnvironmentVariable | `NODE_OPTIONS` 是否生效 |
| 3 | EnableNodeCliInspectArguments | — |
| 4 | **EnableEmbeddedAsarIntegrityValidation** | **1 = 改 asar 会被拒载**；0 = 可原地改 |
| 5 | OnlyLoadAppFromAsar | 1 = 只认 app.asar |
| 6 | LoadBrowserProcessSpecificV8Snapshot | — |
| 7 | GrantFileProtocolExtraPrivileges | — |

Xmind 27.1 实测 wire = `01 08 10110001` → idx4=0（完整性校验关）、idx5=0，可原地改、无需重签。

- **idx4 = 1**：原地改会被拒载。可选：改 exe 的 fuse 字节；或重打包 asar 并把新 hash 写回 exe 的 integrity 字段。两条都属于额外工程，先做可行性判断再动手。
- **idx0 = 1**：从任何继承 `ELECTRON_RUN_AS_NODE=1` 的终端启动应用，Electron 会把 exe 当 Node 跑，秒退且没有输出。必须先 `Remove-Item Env:ELECTRON_RUN_AS_NODE`。
- 查法：Python 读 exe 找哨兵，取后 2 字节后的 ASCII 串；或 `npx @electron/fuses read --app <exe>`。

## 3. 选层：改明文 JS，别碰 V8 字节码缓存

Electron 主进程入口分两种：

- **明文**：`main/main.js`（几 KB 的加载器）+ `renderer/*.js`、`renderer/*.html`（压缩 JS，几百 KB 一个 chunk）。
- **字节码**：`main/main.bytecode`（V8 cached data，几 MB，源字符串只以常量表形式可 grep），由加载器用 `vm.Script(..., {cachedData})` 执行。

**优先改 renderer 的明文 JS**。`*.bytecode` 与 V8 版本绑定，改错会触发 `cachedDataRejected` 直接崩，且没有可读的指令结构；只有 renderer 层判不了、必须动 main 时才考虑它。渲染层短路不保证覆盖 main 侧二次校验，验证时要确认。

## 4. 找判定入口

先 grep 判据串（这些是 store 的字段/函数名，不随压缩改名）：

```
checkFeatureUnlocked  checkActivationValid  subscriptionPlan  subscriptionStatus
isStatusValid  forcesUsingWatermark  watermarkType  perMachineLicenseStatus
```

**定义点 vs 调用点（必做）**：在整棵 `renderer/` 上 grep 计数，**数到「定义形态」的那个文件**——对象字面量 key（`checkFeatureUnlocked:M=>`）或 `return{...machineStatus...}` 所在的共享 store（Xmind 是 `common.js` 的模块 `33102`）；其余 chunk 里全是调用点 `(0,n.Yh)().checkFeatureUnlocked({...})`，只改调用点会把 30+ 处改漏。

store 通常是 Pinia 式工厂：

```js
(name, ()=>{ ... const b=(0,e.computed)(...); const St=M=>{...};
  return { status:b, subscriptionPlan:l, isStatusValid:f, checkActivationValid:St,
           checkFeatureUnlocked:M=>... } })
```

## 5. 多门禁联动：只短路布尔不够

Xmind 实测打了 5 个点，单独改任何一个都会漏：

| 点 | 原语义 | 替换为 | 为什么必须 |
|---|---|---|---|
| `checkFeatureUnlocked` | 联合判定（build flag / 订阅 / checkActivationValid） | `()=>!0` | 所有 feature gate 的总入口 |
| `checkActivationValid` (`St`) | 按 `planType`/`feature` 判多项集合 | `M=>!0` | 第二道判定，被 UI 与 store 各自调用 |
| `status` computed | 由订阅状态 / 机器码推导 `VALID/EXPIRED/TRIAL` | `()=>p.wi.VALID` | 决定 `isStatusValid` 与 watermark 分支 |
| `subscriptionPlan` computed | 合并 FREE/PRO/PREMIUM/团队 → 枚举 map | `()=>{[T.PERSONAL]:r.PROPLUS}` | **大量 UI 用 `=== kc.PRO` / `=== kc.PREMIUM` 做字符串相等**，纯布尔恒真不够 |
| `hasUpgradeTeamPlan` | 是否还有可升级团队 | `()=>!1` | 防止下游走「团队已升级」分支 |

**套餐枚举按区域选**：Xmind 中国区 `subscriptionPlan` 顶层是 `PROPLUS`，非 CN 是 `PREMIUM`（`{[premium]: PROPLUS}` 映射表）。改之前读 `serviceRegion`，用本地最高档，否则 `=== kc.PREMIUM` 的 UI 分支照样落空。

**等长替换工具**：`asar_patch.py` 的 `--edits` 接受 `{"edits":[{"id":"...","find":"<原串>","replace":"<新串>","count":1}]}`：逐条唯一匹配、`len(replace)<=len(find)`、空格 pad 到原长、写回后回读，最后打印改前/改后 sha256。JS 里空白无意义，pad 不影响语法。

**语法门**：把改后的 entry 抽出来跑 `node --check <file>`，exit 0 才继续。补丁后必须由真实启动或 CDP 读回 store 验证，别只信字节比对。

## 6. 实测：UIA 空树 → CDP

Electron 窗口的 UIA 树只有一个空 Pane（Xmind 实测 8 层空节点）。不要在上面耗时间，用 CDP：

```powershell
# 启动：加调试端口；并确保 ELECTRON_RUN_AS_NODE 不在环境里
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
Start-Process "<app>.exe" -ArgumentList "--remote-debugging-port=9333","--remote-allow-origins=*"
# GET http://127.0.0.1:9333/json → [{url, webSocketDebuggerUrl, type:"page"}...]
```

`cdp_eval.mjs` 提供 `targets / eval <url子串> <expr|@file> / click / shot`，直接用 `Runtime.evaluate` 取 store：

```js
// 注入 webpack require（不靠全局，惰性执行时 req.c 是空，用 req.m 取注册表）
webpackChunkxmind_vana.push([["probe"], {}, r => { window.__xmind_req = r; }]);
const ex = window.__xmind_req(33102); const st = ex.Yh();
const g = x => x && typeof x === "object" && "value" in x ? x.value : x;
JSON.stringify({status:g(st.status), plan:g(st.subscriptionPlan),
  cfu:st.checkFeatureUnlocked({planType:"PERSONAL",feature:"action.upgrade"}),
  cav:st.checkActivationValid({planType:"PERSONAL",feature:"action.upgrade"})})
// 期望: {"status":"valid","plan":{"PERSONAL":"PROPLUS"},"cfu":true,"cav":true}
```

要点：
- 每个弹窗是**独立 BrowserWindow / 独立 CDP target**，按 URL 子串匹配（`dialog-map-templates.html`）。
- CDP input 坐标是 CSS px；`Page.captureScreenshot` 是 `devicePixelRatio` 倍（Xmind 实测 1.5）。点卡片要取 `getBoundingClientRect()` 中心，不是文字节点位置。
- 负向验证：动作后 `GET /json` 里 `dialog-paywall` 目标数应为 0。
- 电子窗口的 UIA 无节点时 `verify-ui-win.py dump` 只会看到空 Pane，属正常。

## 7. 失败模式

- **`ELECTRON_RUN_AS_NODE` 继承**：从 DSH 终端启动时该变量为 1（且 fuse idx0=1 放行），exe 当 Node 跑，`exit 9`、无输出。清环境变量后启动即可。
- **日志炸弹**：把 Electron 的 stdout/stderr 重定向到管道后杀死父进程 → 子进程 EPIPE 死循环刷日志，Xmind 实测 `%APPDATA%\...\vana\log\app_*.log` 涨到 3.2 GB。不要保留被放弃的重定向；发现日志异常大先杀进程再删日志。
- **fuse idx4=1 时原地改无效**：先判 fuse 再动手；改完启动报 asar 校验失败即此因，需翻 fuse 或重打包。
- **只改调用点**：`renderer/` 下 35 个 chunk 各含 1 个 `checkFeatureUnlocked` 调用，定义只在共享 store；漏改定义等于没改。
- **只改布尔**：`subscriptionPlan` 被 `=== kc.PRO` / `=== kc.PREMIUM` 比较，必须把枚举设成最高档；区域选错（CN 用 PREMIUM）同样落空。
- **改完不 `node --check`**：等长替换切进字符串/正则边界会留下语法错误，应用启动直接空白。
- **未重启**：Electron 启动时读 asar，改完必须重启；运行中改字节无效。
- **自动更新覆盖**：更新会整体替换 app.asar，补丁失效；按新版本重定位。
- **验证边界**：CDP 读 store 只能证明渲染层判定放开；导出/打印等走 main 进程的路径（`main.box bytecode`）可能另有校验，要端到端跑一次真实导出落盘再下结论。
