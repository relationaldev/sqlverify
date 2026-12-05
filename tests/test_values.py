import datetime as dt
import decimal

from sqlverify.values import canon, dec_text, instant, parse_money, plain_text


def test_money_is_read_as_an_exact_number():
    # fault 1 of the earlier tool: money kept as the server's locale text, compared with a number
    assert parse_money("$1,500,000.00") == {"dec": "1500000"}
    assert parse_money("-$1.25") == {"dec": "-1.25"}
    assert parse_money("($1.25)") == {"dec": "-1.25"}
    assert parse_money("$0.50") == {"dec": "0.5"}


def test_money_in_an_unknown_form_never_equals_a_number():
    v = parse_money("1.500.000,00 EUR")
    assert isinstance(v, str) and v.startswith("MONEY-TEXT:")


def test_decimals_keep_forty_digits():
    a = decimal.Decimal("5.015398152221733391992960845138765432101")
    b = decimal.Decimal("5.015398152221733391992960845138765432102")
    assert dec_text(a) != dec_text(b)
    assert dec_text(decimal.Decimal("1.500")) == "1.5"
    assert dec_text(decimal.Decimal("0E-10")) == "0"


def test_canonical_forms():
    assert canon(dt.datetime(2024, 2, 29, 10, 0, 0, 500000)) == "TS:2024-02-29 10:00:00.5"
    assert canon(dt.date(2024, 2, 29)) == "D:2024-02-29"
    assert canon(b"\x00\xff") == "HEX:00ff"
    assert canon(float("nan")) == "NaN"
    assert plain_text({"dec": "1.5"}) == "1.5"
    assert plain_text("TS:2020-01-01 00:00:00") == "2020-01-01 00:00:00"


def test_instant_puts_a_zoned_timestamp_at_utc():
    # second run: date and time values are compared as instants
    assert instant("TSZ:2008-09-01 00:00:00") == "TS:2008-09-01 00:00:00"
    assert instant("TSZ:2020-01-01 10:00:00.123456+05:30") == "TS:2020-01-01 04:30:00.123456"
    assert instant("TSZ:2020-01-01 01:00:00-02") == "TS:2020-01-01 03:00:00"
    assert instant("TSZ:2020-01-01 10:00:00.500Z") == "TS:2020-01-01 10:00:00.5"
    assert instant("TSZ:infinity") == "TS:infinity"
    assert instant("TS:2020-01-01 10:00:00") == "TS:2020-01-01 10:00:00"
    assert instant("D:2020-01-01") == "D:2020-01-01"


def test_driver_values_with_a_zone_become_the_same_instant():
    # pymssql gives datetimeoffset with its offset; the canonical value is the UTC instant
    v = canon(dt.datetime(2020, 1, 1, 10, 0, 0, 123456, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))))
    assert v == "TSZ:2020-01-01 04:30:00.123456"
    assert instant(v) == canon(dt.datetime(2020, 1, 1, 4, 30, 0, 123456))
