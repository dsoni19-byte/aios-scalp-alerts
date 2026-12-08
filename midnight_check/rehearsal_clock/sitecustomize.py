"""REHEARSAL ONLY (collector/midnight_check.py --rehearse): move the clock forward by CLOCK_AHEAD_HOURS.  Never on in a real run."""
import datetime as _d
import os

try:
    import pandas  # noqa: F401 -- compiled parts must load against the real clock types, or the interpreter crashes
except ImportError:
    pass

_ahead = _d.timedelta(hours=float(os.environ.get("CLOCK_AHEAD_HOURS", "0")))
_datetime, _date = _d.datetime, _d.date


class _DTMeta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _datetime)


class _DMeta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _date)


class datetime(_datetime, metaclass=_DTMeta):
    @classmethod
    def now(cls, tz=None):
        return _datetime.now(tz) + _ahead

    @classmethod
    def utcnow(cls):
        return _datetime.now(_d.timezone.utc).replace(tzinfo=None) + _ahead

    @classmethod
    def today(cls):
        return _datetime.now() + _ahead


class date(_date, metaclass=_DMeta):
    @classmethod
    def today(cls):
        return (_datetime.now() + _ahead).date()


_d.datetime, _d.date = datetime, date
