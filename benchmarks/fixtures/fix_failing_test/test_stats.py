from stats import average, median


def test_average():
    assert average([1, 2, 3]) == 2


def test_median():
    assert median([1, 3, 2]) == 2
    assert median([4, 1, 3, 2]) == 2.5
