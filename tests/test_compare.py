from sqlverify.compare import compare_results, multiset_diff, type_family


def test_type_families():
    assert type_family("number(10,0)") == type_family("integer") == type_family("money") == "exact"
    assert type_family("timestamp(0)") == "timestamp"
    assert type_family("character varying(60)") == "text"
    assert type_family("double precision") == "float"


def test_multiset_diff_counts_duplicates():
    a = [[1, "x"], [1, "x"], [2, "y"]]
    b = [[1, "x"], [2, "y"], [2, "y"]]
    o1, o2 = multiset_diff(a, b)
    assert o1 == [[1, "x"]] and o2 == [[2, "y"]]


def test_multiset_diff_is_linear_on_many_differing_rows():
    a = [[i, "a"] for i in range(20000)]
    b = [[i, "b"] for i in range(20000)]
    o1, o2 = multiset_diff(a, b)
    assert len(o1) == len(o2) == 20000


def test_floats_at_tolerance():
    o1, o2 = multiset_diff([[0.1 + 0.2]], [[0.3]])
    assert not o1 and not o2


def test_number_against_integer_is_a_type_change_not_a_difference():
    c = compare_results([("n", "number")], [[{"dec": "5"}]], [("n", "integer")], [[5]])
    assert c.values_equal and c.shape_equal and c.type_changes


def test_money_against_decimal_compares_values():
    c = compare_results([("m", "money")], [[{"dec": "1500000"}]], [("m", "numeric(19,4)")],
                        [[{"dec": "1500000.0000"}]])
    assert c.values_equal


def test_null_against_empty_string_differs():
    c = compare_results([("a", "varchar2(10)")], [[None]], [("a", "text")], [[""]])
    assert not c.values_equal and c.differing_columns == ["a"]


def test_text_against_number_is_not_comparable():
    c = compare_results([("a", "text")], [["1"]], [("a", "integer")], [[1]])
    assert c.not_comparable and not c.shape_equal


def test_date_against_midnight_timestamp():
    c = compare_results([("d", "timestamp(0)")], [["TS:2020-01-01 00:00:00"]], [("d", "date")], [["D:2020-01-01"]])
    assert c.values_equal


def test_oracle_date_against_postgres_timestamptz_compares_instants():
    # the first run's false alarm: Oracle DATE (TS:) against PostgreSQL timestamptz read at UTC (TSZ:) as text
    c = compare_results([("d", "timestamp(0)")], [["TS:2008-09-01 00:00:00"], ["TS:2026-12-04 10:25:19"]],
                        [("d", "timestamptz")], [["TSZ:2008-09-01 00:00:00"], ["TSZ:2026-12-04 10:25:19"]])
    assert c.values_equal and c.shape_equal


def test_different_instants_still_differ():
    c = compare_results([("d", "timestamp(0)")], [["TS:2008-09-01 00:00:00"]],
                        [("d", "timestamptz")], [["TSZ:2008-09-01 00:00:01"]])
    assert not c.values_equal and c.differing_columns == ["d"]


def test_zoned_values_with_offsets_compare_at_utc():
    c = compare_results([("d", "datetimeoffset")], [["TSZ:2020-01-01 04:30:00"]],
                        [("d", "timestamp with time zone")], [["TSZ:2020-01-01 10:00:00+05:30"]])
    assert c.values_equal


def test_date_against_timestamptz_at_midnight():
    c = compare_results([("d", "date")], [["D:2020-01-01"]], [("d", "timestamptz")], [["TSZ:2020-01-01 00:00:00"]])
    assert c.values_equal


def test_row_checksum_form_is_the_same_for_both_types():
    # rows.checksum hashes normalize(v): a table holding Oracle DATE and PostgreSQL timestamptz must hash alike
    from sqlverify.compare import normalize, row_key
    assert row_key([normalize("TS:2008-09-01 00:00:00")]) == row_key([normalize("TSZ:2008-09-01 00:00:00")])
