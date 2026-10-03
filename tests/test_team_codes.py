from app.team_codes import is_valid_team_code, normalize_custom_code


def test_normalize_strips_and_uppercases():
    assert normalize_custom_code("  falcons  ") == "FALCONS"
    assert normalize_custom_code("thistle-49") == "THISTLE-49"


def test_valid_codes():
    assert is_valid_team_code("FALCON07")
    assert is_valid_team_code("TEAM-1")
    assert is_valid_team_code("TEAM_1")
    assert is_valid_team_code("A")
    assert is_valid_team_code("A" * 32)


def test_invalid_codes():
    assert not is_valid_team_code("")
    assert not is_valid_team_code("TEAM NAME")  # spaces not allowed — must be typeable back
    assert not is_valid_team_code("TEAM!")  # no symbols beyond hyphen/underscore
    assert not is_valid_team_code("A" * 33)  # over the length cap
