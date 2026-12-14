"""The exceptions python-registry's callers catch, in python-registry's hierarchy.

    RegistryException
      +-- RegistryStructureDoesNotExist
      |     +-- Registry.RegistryKeyNotFoundException   (also a crow_regf.KeyNotFound)
      |     +-- Registry.RegistryValueNotFoundException (also a crow_regf.ValueNotFound)
      +-- ParseException                                 (also a crow_regf.HiveError)

Kept as python-registry has it, so an `except` written against python-registry
catches the same failures after the move; and ParseException IS a
crow_regf.HiveError, so code written against crow_regf catches it too.
"""

from .hive import HiveError


class RegistryException(Exception):
    """Every failure the adapter raises."""

    def __init__(self, value=""):
        super(RegistryException, self).__init__(value)
        self.value = value


class RegistryStructureDoesNotExist(RegistryException):
    """A structure asked for is not there (a key or value that is not found)."""


class ParseException(RegistryException, HiveError):
    """A file that is not a registry hive (raised by Registry.Registry)."""
