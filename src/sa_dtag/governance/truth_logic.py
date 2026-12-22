"""Strong Kleene three-valued governance logic."""

from sa_dtag.schemas.common import TruthValue


def validate_values(values):

    for value in values:

        if not isinstance(value, TruthValue):

            raise TypeError(
                "Three-valued logic requires TruthValue inputs"
            )


def truth_not(value: TruthValue) -> TruthValue:

    validate_values((value,))

    if value == TruthValue.TRUE:

        return TruthValue.FALSE

    if value == TruthValue.FALSE:

        return TruthValue.TRUE

    return TruthValue.UNKNOWN


def truth_and(*values: TruthValue) -> TruthValue:

    validate_values(values)

    if TruthValue.FALSE in values:

        return TruthValue.FALSE

    if TruthValue.UNKNOWN in values:

        return TruthValue.UNKNOWN

    return TruthValue.TRUE


def truth_or(*values: TruthValue) -> TruthValue:

    validate_values(values)

    if TruthValue.TRUE in values:

        return TruthValue.TRUE

    if TruthValue.UNKNOWN in values:

        return TruthValue.UNKNOWN

    return TruthValue.FALSE
