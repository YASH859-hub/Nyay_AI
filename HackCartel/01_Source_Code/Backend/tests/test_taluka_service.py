from types import SimpleNamespace

from backend.app.services.taluka import TalukaService
from backend.app.services.exceptions import ResourceNotFoundError


class FakeTalukaRepository:
    def __init__(self):
        self.names = ["Mukhed", "Mudkhed"]

    def get_by_name(self, name):
        normalized = name.strip().casefold()
        for item in self.names:
            if item.casefold() == normalized:
                return SimpleNamespace(name=item)
        return None

    def exists(self, name):
        return self.get_by_name(name) is not None

    def count(self):
        return len(self.names)


def test_taluka_normalization_and_unknown_validation():
    service = TalukaService(FakeTalukaRepository())
    assert service.normalize_taluka("  mUKHED ").name == "Mukhed"
    assert service.validate_taluka("Unknown").valid is False
    assert service.taluka_exists("Mudkhed") is True
    assert service.count_talukas() == 2
    try:
        service.get_taluka_by_name("Unknown")
    except ResourceNotFoundError:
        pass
    else:
        raise AssertionError("Unknown taluka must be not found")
