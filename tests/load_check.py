"""冒烟测试：把插件装进一个最小的 NoneBot 实例并加载。

用法：
    python tests/load_check.py

不依赖 pytest，CI 和本地都能直接跑。
"""

from __future__ import annotations

import sys


def main() -> int:
    import nonebot

    nonebot.init(driver="~none", command_start={"/"})
    plugin = nonebot.load_plugin("nonebot_plugin_efthelper")
    if plugin is None:
        print("FAIL: load_plugin 返回 None，插件加载失败", file=sys.stderr)
        return 1

    meta = plugin.metadata
    if meta is None or not meta.name:
        print("FAIL: 缺少 __plugin_meta__ 或未填写 name", file=sys.stderr)
        return 1
    if meta.type not in ("application", "library"):
        print("FAIL: __plugin_meta__.type 必须是 application 或 library", file=sys.stderr)
        return 1
    if not meta.supported_adapters:
        print("FAIL: 未声明 supported_adapters", file=sys.stderr)
        return 1

    from nonebot.matcher import matchers

    count = sum(len(v) for v in matchers.values())
    if count == 0:
        print("FAIL: 没有注册任何 matcher", file=sys.stderr)
        return 1

    print(f"OK: {meta.name} | type={meta.type} | matchers={count}")
    print(f"    adapters={sorted(meta.supported_adapters)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
