#!/usr/bin/env python3
"""NYSE 交易日历（规则生成，2026-2035）：休市日 + 提前收盘日。

替代各 update_*.py 分散硬编码的 HOLIDAYS（会过期，2028 年起把假日当
交易日）。规则：元旦/六月节/独立日/圣诞节周末观察日、MLK（1月第3周一）、
总统日（2月第3周一）、耶稣受难日（复活节前周五，Computus 计算）、
阵亡将士（5月最后周一）、劳动节（9月第1周一）、感恩节（11月第4周四）。
提前收盘（13:00 ET）：感恩节次日、圣诞节前一交易日（12/24 为交易日时，
或 12/23 当 12/24 为观察休市时）、独立日前一交易日（7/3 为交易日时，
或 7/2 当 7/3 为观察休市/周末时）。
"""
import datetime

def _observed(d):
    if d.weekday() == 5:
        return d - datetime.timedelta(days=1)
    if d.weekday() == 6:
        return d + datetime.timedelta(days=1)
    return d

def _nth_weekday(year, month, weekday, n):
    d = datetime.date(year, month, 1)
    return d + datetime.timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))

def _last_weekday(year, month, weekday):
    d = (datetime.date(year + (month == 12), month % 12 + 1, 1)
         - datetime.timedelta(days=1))
    return d - datetime.timedelta(days=(d.weekday() - weekday) % 7)

def _good_friday(year):
    # Anonymous Gregorian computus 求复活节周日，再减 2 天
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return datetime.date(year, month, day) - datetime.timedelta(days=2)

def holidays_for_year(year):
    return {
        _observed(datetime.date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _good_friday(year),
        _last_weekday(year, 5, 0),
        _observed(datetime.date(year, 6, 19)),
        _observed(datetime.date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4),
        _observed(datetime.date(year, 12, 25)),
    }

def _is_trading(d, hol):
    return d.weekday() < 5 and d not in hol

def early_closes_for_year(year):
    hol = holidays_for_year(year) | holidays_for_year(year + 1)
    out = set()
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    out.add(thanksgiving + datetime.timedelta(days=1))
    for anchor in (datetime.date(year, 12, 25), datetime.date(year, 7, 4)):
        obs = _observed(anchor)
        d = obs - datetime.timedelta(days=1)
        while not _is_trading(d, hol):
            d -= datetime.timedelta(days=1)
        # 仅当提前收盘日紧邻假期/周末时成立（12/24、7/3 或观察日前一日）
        if (obs - d).days <= 3:
            out.add(d)
    return {d for d in out if _is_trading(d, hol)}

def _build(fn, years=range(2026, 2036)):
    s = set()
    for y in years:
        s |= fn(y)
    return {d.isoformat() for d in s}

HOLIDAYS = _build(holidays_for_year)
EARLY_CLOSE = _build(early_closes_for_year)

def is_trading_day(d):
    if isinstance(d, datetime.datetime):
        d = d.date()
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS

def prev_trading_day(d):
    if isinstance(d, datetime.datetime):
        d = d.date()
    d -= datetime.timedelta(days=1)
    while not is_trading_day(d):
        d -= datetime.timedelta(days=1)
    return d

def expected_last_close_date(now_et):
    """最近一个已收盘交易日（评分/日线数据应达到的日期）。"""
    d = now_et.date()
    close_min = 780 if d.isoformat() in EARLY_CLOSE else 960
    if is_trading_day(d) and now_et.hour * 60 + now_et.minute >= close_min:
        return d
    return prev_trading_day(d)

if __name__ == "__main__":
    for y in (2026, 2027, 2028):
        print(y, sorted(d for d in HOLIDAYS if d.startswith(str(y))))
        print(y, "early", sorted(d for d in EARLY_CLOSE if d.startswith(str(y))))
