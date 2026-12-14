"""通用小工具：时间、JSON。"""
import json
from datetime import datetime, timedelta, timezone


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    """UTC ISO-8601 毫秒，结尾 Z。字符串可直接按字典序比较大小。"""
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.') + '%03dZ' % (dt.microsecond // 1000)


def now_iso():
    return iso(utcnow())


def iso_after(**kw):
    return iso(utcnow() + timedelta(**kw))


def iso_before(**kw):
    return iso(utcnow() - timedelta(**kw))


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
