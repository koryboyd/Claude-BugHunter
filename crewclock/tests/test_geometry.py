from crewclock.geometry import center_anchor, feet_anchor, point_in_polygon, polygon_area

SQUARE = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
TRI = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]


def test_point_in_polygon_inside_and_outside():
    assert point_in_polygon((0.5, 0.5), SQUARE)
    assert not point_in_polygon((1.5, 0.5), SQUARE)
    assert not point_in_polygon((0.5, -0.1), SQUARE)
    assert point_in_polygon((0.1, 0.1), TRI)
    assert not point_in_polygon((0.9, 0.9), TRI)


def test_point_in_polygon_degenerate():
    assert not point_in_polygon((0.5, 0.5), [(0.0, 0.0), (1.0, 1.0)])


def test_polygon_area():
    assert polygon_area(SQUARE) == 1.0
    assert polygon_area(TRI) == 0.5
    assert polygon_area([(0.0, 0.0)]) == 0.0


def test_feet_anchor_is_bottom_centre():
    assert feet_anchor((100.0, 50.0, 300.0, 250.0), 400, 500) == (0.5, 0.5)
    assert center_anchor((100.0, 50.0, 300.0, 250.0), 400, 500) == (0.5, 0.3)


def test_anchor_clamped():
    x, y = feet_anchor((-50.0, 0.0, 10.0, 9999.0), 400, 500)
    assert 0.0 <= x <= 1.0 and y == 1.0
