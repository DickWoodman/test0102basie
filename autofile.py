# -*- coding: utf-8 -*-
"""
自运行文件节点的全部逻辑。

对外只有一个入口 handle(mode, folder, suffix, name)，返回 BridgeResult：
    outputs = (path,)  与 executorinfo 的输出槽 path 对应（未找到时为空串）
    meta    = {found, name, path, message, error}  仅供 HTML 里的 JS 判断用

done.json 格式：只存文件名的 JSON 数组，如 ["a.mp4", "b.mp4"]。
"""
import os
import json
import time
import threading
import traceback

DONE_NAME = "done.json"
_TMP_NAME = "done.json.tmp"
STABLE_SECONDS = 3.0          # 文件大小/修改时间连续这么久不变，才认为写入完成

# 永远不当作"待处理文件"的名字（即后缀为 .json 时也不会处理 done.json 自己）
_EXCLUDE = {os.path.normcase(DONE_NAME), os.path.normcase(_TMP_NAME)}

_lock = threading.RLock()
# 扫描缓存：{文件夹key: {文件名key: {"sig": (size, mtime_ns), "since": 时间戳}}}
_seen = {}


class AutoFileError(Exception):
    """预期内的错误（用户配置/文件问题），会以文字形式回报给 UI。"""


# ───────────────────────── 返回值 ─────────────────────────

def _result(**meta):
    # 在函数内导入：signals.py 位于框架 backend/ 目录
    from signals import BridgeResult

    meta.setdefault("found", False)
    meta.setdefault("name", "")
    meta.setdefault("path", "")
    meta.setdefault("message", "")
    meta.setdefault("error", "")
    out_path = meta["path"] if meta["found"] else ""
    return BridgeResult(outputs=(out_path,), meta=meta)


# ───────────────────────── 参数规范化 ─────────────────────────

def _norm_folder(folder):
    f = (folder or "").strip().strip('"').strip("'").strip()
    if not f:
        raise AutoFileError("请填写文件夹位置")
    f = os.path.normpath(os.path.expanduser(f))
    if not os.path.isdir(f):
        raise AutoFileError("文件夹不存在：" + f)
    return f


def _norm_suffix(suffix):
    s = (suffix or "").strip().strip('"').strip("'").lstrip("*").strip().lower()
    if not s or s == ".":
        raise AutoFileError("请填写后缀，例如 .mp4")
    if not s.startswith("."):
        s = "." + s
    if any(c in s for c in '\\/:*?"<>|'):
        raise AutoFileError("后缀包含非法字符：" + s)
    return s


# ───────────────────────── done.json 读写 ─────────────────────────

def _done_path(folder):
    return os.path.join(folder, DONE_NAME)


def _read_done(folder):
    """读取已处理文件名列表。文件不存在或为空 → []；内容损坏 → 抛错（暂停处理）。"""
    p = _done_path(folder)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        raise AutoFileError("无法读取 %s：%s" % (DONE_NAME, e))
    if not text.strip():
        return []
    try:
        data = json.loads(text)
    except ValueError as e:
        raise AutoFileError("%s 不是有效的 JSON，已暂停处理（可点“清空文件”重置）：%s" % (DONE_NAME, e))
    if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
        raise AutoFileError("%s 格式应为文件名字符串数组，已暂停处理（可点“清空文件”重置）" % DONE_NAME)
    return data


def _write_done(folder, names):
    """原子写入：先写临时文件，再整体替换，避免写到一半留下损坏文件。"""
    p = _done_path(folder)
    tmp = os.path.join(folder, _TMP_NAME)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(names, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise AutoFileError("写入 %s 失败：%s" % (DONE_NAME, e))


# ───────────────────────── 扫描 ─────────────────────────

def _is_openable(path):
    """文件被其它程序独占写入时（Windows 上常见）打不开，视为尚未写完。"""
    try:
        with open(path, "rb"):
            return True
    except OSError:
        return False


def _list_candidates(folder, suffix, done_keys):
    """
    返回 (稳定且未处理的文件名列表[按文件名升序], 还在等待写完的文件数)。

    稳定判定：(大小, 修改时间) 连续 STABLE_SECONDS 秒没有变化，且文件能正常打开。
    首次见到的文件以其修改时间作为"起始稳定时间"，所以早就放在那里的文件会立即通过，
    而刚创建/正在写入的文件要等一会儿。
    """
    now = time.time()
    fkey = os.path.normcase(folder)

    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError as e:
        raise AutoFileError("无法读取文件夹：%s" % e)

    stable, waiting = [], 0
    with _lock:
        old = _seen.get(fkey, {})
        new = {}
        for e in entries:
            name = e.name
            nkey = os.path.normcase(name)
            if nkey in _EXCLUDE:
                continue
            if not name.lower().endswith(suffix):
                continue
            try:
                if not e.is_file():
                    continue
                st = e.stat()
            except OSError:
                continue
            if nkey in done_keys:
                continue

            sig = (st.st_size, st.st_mtime_ns)
            rec = old.get(nkey)
            if rec is None:
                rec = {"sig": sig, "since": min(now, st.st_mtime)}
            elif rec["sig"] != sig:
                rec = {"sig": sig, "since": now}
            new[nkey] = rec

            if now - rec["since"] >= STABLE_SECONDS and _is_openable(e.path):
                stable.append(name)
            else:
                waiting += 1
        _seen[fkey] = new  # 同时清理了已消失/已处理文件的缓存

    stable.sort(key=lambda n: (n.lower(), n))
    return stable, waiting


def _done_keys(folder):
    return {os.path.normcase(n) for n in _read_done(folder)}


# ───────────────────────── 三个动作 ─────────────────────────

def scan(folder, suffix):
    """扫描：返回下一个待处理文件，不写 done.json。"""
    folder = _norm_folder(folder)
    suffix = _norm_suffix(suffix)
    stable, waiting = _list_candidates(folder, suffix, _done_keys(folder))
    if stable:
        name = stable[0]
        return _result(found=True, name=name,
                       path=os.path.normpath(os.path.join(folder, name)))
    if waiting:
        return _result(message="监控中，%d 个文件等待写入完成" % waiting)
    return _result(message="监控中，暂无新文件")


def commit(folder, suffix, name=""):
    """
    记录并确认输出：把文件名写入 done.json，成功后才返回路径。
    name 非空 → 确认 scan 阶段选中的那个文件（再次校验它仍然存在且未被处理）；
    name 为空 → 手动运行路径，自己挑选下一个待处理文件。
    """
    folder = _norm_folder(folder)
    suffix = _norm_suffix(suffix)

    with _lock:
        done = _read_done(folder)
        keys = {os.path.normcase(n) for n in done}

        if name:
            if name != os.path.basename(name) or "/" in name or "\\" in name:
                raise AutoFileError("文件名无效：" + name)
            full = os.path.join(folder, name)
            nkey = os.path.normcase(name)
            if (nkey in _EXCLUDE or nkey in keys
                    or not os.path.isfile(full) or not _is_openable(full)):
                return _result(message="文件已不可用，已跳过：" + name)
        else:
            stable, waiting = _list_candidates(folder, suffix, keys)
            if not stable:
                msg = ("%d 个文件仍在写入，已跳过" % waiting) if waiting else "没有未处理的文件，已跳过"
                return _result(message=msg)
            name = stable[0]
            full = os.path.join(folder, name)

        done.append(name)
        _write_done(folder, done)   # 写失败会抛错 → 不会输出给下游

    return _result(found=True, name=name, path=os.path.normpath(full))


def clear(folder):
    """清空 done.json；文件不存在则创建一个空的。"""
    folder = _norm_folder(folder)
    with _lock:
        _write_done(folder, [])
    return _result(message="已清空 " + DONE_NAME)


# ───────────────────────── 统一入口 ─────────────────────────

def handle(mode="scan", folder="", suffix="", name=""):
    try:
        if mode == "scan":
            return scan(folder, suffix)
        if mode == "commit":
            return commit(folder, suffix, name)
        if mode == "clear":
            return clear(folder)
        raise AutoFileError("未知模式：%r" % (mode,))
    except AutoFileError as e:
        return _result(error=str(e))
    except Exception as e:  # 兜底：不让异常打断 UI，同时在终端留下堆栈
        traceback.print_exc()
        return _result(error="%s: %s" % (type(e).__name__, e))
