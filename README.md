# nonebot-plugin-efthelper

查询《逃离塔科夫》服务器状态、玩家资料，以及**邪教圈献祭推荐**。

> 数据来源：[tarkov.dev](https://tarkov.dev)（服务器状态、物品行情、玩家资料）
> 与 [eftforge](https://www.eftforge.com)（更实时的玩家档案与角色立绘）。
> 本项目与 Battlestate Games、tarkov.dev、eftforge 均无关联。

## 功能

| 命令 | 说明 |
|---|---|
| `/eftstatus` | 查看三个模式（PvP / PvP 赛季 / PvE）的服务器状态 |
| `/player <模式> <角色ID 或 昵称>` | 玩家资料卡片：等级、转生、结局、EXP、PMC/SCAV 战绩、成就 |
| `/eftcircle <模式>` | 邪教圈献祭推荐：一次给出 35 万档与 40 万档的最优解 |
| `/eftreload [模式]` | 手动刷新昵称索引（仅超级用户） |

模式取值：`pvp`（正式服）、`pvps`（PvP 赛季）、`pve`。

### 邪教圈献祭推荐

一次给出**两个阈值**下的最优解，方便比较「凑 35 万还是 40 万」：

| 阈值 | 说明 |
|---|---|
| ≥ ₽350,001 | 14 小时档，稀有战利品概率大增 |
| ≥ ₽400,000 | 14 小时档 + 奖励池升级（藏身处工艺物/任务物概率更高） |

- 每个阈值都跑 1~5 件，取**性价比最高**（基准/成本最大）的那档；
- 同一种物品允许买多份，价格随件数递增 2% 的保守系数；
- **只推荐能放进仪式圈的物品**：白名单来自 SPT 的 `items.json`（仪式圈隐藏容器的网格过滤器），补丁后新增、数据里没有的物品一律不推荐；
- 行情缓存 6 小时，启动后每 10 分钟后台预热一次。

## 安装

使用 NB-CLI：

```bash
nb plugin install nonebot-plugin-efthelper
```

或在 `pyproject.toml` 的 `[tool.nonebot]` 里加入插件名。

插件需要 OneBot V11 适配器：

```bash
nb adapter install nonebot-adapter-onebot
```

## 配置

在 `.env` 中填写，全部可选：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `EFT_CACHE_DIR` | localstore 缓存目录 | 行情/缓存文件位置 |
| `EFT_HTTP_TIMEOUT` | `25.0` | HTTP 超时（秒） |
| `EFT_USER_AGENT` | `nonebot-plugin-efthelper` | 请求 UA（tarkov.dev 要求自定义 UA） |
| `EFT_CIRCLE_DEFAULT_THRESHOLD` | `350001` | 献祭阈值，14 小时档 |
| `EFT_CIRCLE_MAX_ITEMS` | `5` | 最多几件 |
| `EFT_CIRCLE_PRICE_FACTOR` | `1.0` | 买 1 件时的价格系数 |
| `EFT_CIRCLE_PRICE_FACTOR_STEP` | `0.02` | 每多一件追加的系数 |
| `EFT_CIRCLE_MAX_SAME_ITEM` | `0` | 同一件最多几份，0 = 不限 |
| `EFT_CIRCLE_CARD_ENABLED` | `true` | 是否发送卡片图 |
| `EFT_CIRCLE_WARM_ENABLED` | `true` | 是否后台预热行情 |
| `EFT_CIRCLE_WARM_INTERVAL_MINUTES` | `10.0` | 预热间隔（分钟） |
| `EFT_EFTFORGE_ENABLED` | `true` | 是否优先用 eftforge 取玩家档案 |
| `EFT_EFTFORGE_BASE` | `https://www.eftforge.com` | eftforge 地址 |
| `EFT_EFTFORGE_KEY` | 空 | eftforge 的 X-Atlas-Key（可选） |
| `EFT_EFTFORGE_ART_BRIGHTNESS` | `0.85` | 立绘压暗系数 |

## 效果

- 玩家卡片：左侧角色胸像、右侧昵称/等级/转生/结局/EXP 进度条、PMC 与 SCAV 双栏战绩、成就列表；
- 邪教圈卡片：左右分栏对比两个阈值的最优解，列出献祭组合、成本与节省额。

![邪教圈推荐](docs/preview/eftcircle_dual_all.png)

## 许可证

MIT
