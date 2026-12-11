# 阵营图标资源

`usec.png` 和 `bear.png` 是 **USEC / BEAR 阵营徽章的 alpha 蒙版**（L 模式灰度图），
运行时按阵营配色重新染色，所以只需要存蒙版，体积很小。

| 文件 | 尺寸 | 体积 | 来源 |
| --- | --- | --- | --- |
| `usec.png` | 205×256 | ~7 KB | [USEC Emblem](https://static.wikia.nocookie.net/escapefromtarkov_gamepedia/images/b/bf/USEC_Emblem.png) |
| `bear.png` | 222×256 | ~12 KB | [BEAR Icon](https://static.wikia.nocookie.net/escapefromtarkov_gamepedia/images/a/a1/BEAR_Icon.png) |

两张图都来自 [Escape from Tarkov Wiki (Fandom)](https://escapefromtarkov.fandom.com/)，
原始文件为 896px 高的 WebP，此处等比缩放到 256px 高并只保留 alpha 通道。

## 版权

USEC / BEAR 徽章是 **Battlestate Games** 的版权素材，此处按同人项目惯例用于
粉丝向机器人，与原项目 [the-hideout/stash](https://github.com/the-hideout/stash)
使用 tarkov.dev 物品图标、Boss 立绘等游戏素材的做法一致。

若版权方有异议，删除这两个文件即可——插件会自动退回纯文字徽章
（见 `card.py` 的 `faction_icon()`，找不到文件时返回 `None`）。

## 重新生成

```bash
python scripts/fetch_faction_icons.py
```
