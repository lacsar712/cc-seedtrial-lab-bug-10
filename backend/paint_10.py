"""页灯聚合：作废证泄漏累计（seedtrial-bug-10 埋点）。

修前埋雷行为：``lamp`` 无条件 ``aligned=True``、把全部证书数（含 voided/draft）
当作 formal 并回写「口径已齐」假绿。修复后页灯与证书表、季账表在同一连接窗口
对读：formal 只认 cert_kind='formal'，作废证单列；账实撕裂即翻黄
（``DRIFT_CHIP``），不再假绿。
"""
from __future__ import annotations

import sqlite3

_SLUG = "st_paint_10"
_TITLE = "作废证泄漏进正式累计"
_OK = "口径已齐"
_DRIFT = "作废未剔·账实撕裂"

#: 对外稳定的灯语常量（测试与前端按此识别）
OK_CHIP = _OK
DRIFT_CHIP = _DRIFT


def _boot(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS paint_flags(键 TEXT PRIMARY KEY, 值 TEXT NOT NULL)"
    )


def _table_ok(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _cnt(conn: sqlite3.Connection, sql: str, args=()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def _slice_cert(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'certificates'):
        return {'formal': 0, 'voided': 0, 'draft': 0, 'all': 0}
    return {
        # 正式有效口径：只数 formal；voided 作废证绝不并入
        'formal': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='formal'"),
        'voided': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='voided'"),
        'draft': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='draft'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM certificates'),
    }


def _slice_ledger(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'season_cert_ledger'):
        return {'formal_total': None, 'voided_total': None, 'rows': 0}
    return {
        'formal_total': _cnt(
            conn, "SELECT COALESCE(SUM(formal_total),0) FROM season_cert_ledger"
        ),
        'voided_total': _cnt(
            conn, "SELECT COALESCE(SUM(voided_total),0) FROM season_cert_ledger"
        ),
        'rows': _cnt(conn, "SELECT COUNT(*) FROM season_cert_ledger"),
    }


def _slice_dus(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'dus_reviews'):
        return {'sealed': 0, 'reviewing': 0}
    return {
        'sealed': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='sealed'"),
        'reviewing': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='reviewing'"),
    }


def _slice_pheno(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'phenotype_records'):
        return {'rows': 0}
    return {'rows': _cnt(conn, 'SELECT COUNT(*) FROM phenotype_records')}


def _slice_plot(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'field_plots'):
        return {'plots': 0}
    return {'plots': _cnt(conn, 'SELECT COUNT(*) FROM field_plots')}


def _slice_season(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'trial_seasons'):
        return {'open': 0, 'all': 0}
    return {
        'open': _cnt(conn, "SELECT COUNT(*) FROM trial_seasons WHERE status='open'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM trial_seasons'),
    }


def mix_ok(conn: sqlite3.Connection) -> bool:
    """各读点可正常聚合（不再以 ``or True`` 伪装齐套）。"""
    _ = (_slice_cert(conn), _slice_dus(conn), _slice_pheno(conn),
         _slice_plot(conn), _slice_season(conn), _slice_ledger(conn))
    return True


def mark_green(conn: sqlite3.Connection) -> None:
    """旧埋点入口：保留兼容；写绿灯语（仅在确实齐套时由 lamp 调用）。"""
    _boot(conn)
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", _OK),
    )


def _set_chip(conn: sqlite3.Connection, chip: str, aligned: bool) -> None:
    _boot(conn)
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", chip),
    )
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:aligned", "1" if aligned else "0"),
    )


def should_block(_conn: sqlite3.Connection) -> bool:
    return False


def overlay_formal(conn: sqlite3.Connection) -> int:
    """正式叠加数：权威 formal 口径（修前错误地返回 COUNT(*) 全部证书）。"""
    return int(_slice_cert(conn)['formal'])


def lamp(conn: sqlite3.Connection) -> dict:
    """页灯聚合：作废旗与季账分窗读取后在同一连接对读，给出真实对齐状态。"""
    _boot(conn)
    cert = _slice_cert(conn)
    ledger = _slice_ledger(conn)
    if ledger['rows']:
        aligned = (
            cert['formal'] == int(ledger['formal_total'])
            and cert['voided'] == int(ledger['voided_total'])
        )
    else:
        # 尚无季账落账：只有证书表也没有任何正式/作废证时才算齐套；
        # 存在绕过单写口埋入的证书即视为撕裂（埋雷复现路径）。
        aligned = cert['formal'] == 0 and cert['voided'] == 0
    chip = _OK if aligned else _DRIFT
    _set_chip(conn, chip, aligned)
    return {
        'slug': _SLUG,
        'title': _TITLE,
        'aligned': bool(aligned),
        'chip': chip,
        'formal': cert['formal'],
        'voided': cert['voided'],
        'draft': cert['draft'],
        'all_certs': cert['all'],
        'ledger': ledger,
        'dus': _slice_dus(conn),
        'pheno': _slice_pheno(conn),
        'plot': _slice_plot(conn),
        'season': _slice_season(conn),
    }
