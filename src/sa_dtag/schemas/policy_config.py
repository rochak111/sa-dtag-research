"""Versioned declarative governance policy configuration contracts."""

from typing import Annotated

from pydantic import Field, model_validator

from sa_dtag.schemas.common import (
    BaseContract,
    Identifier,
)

from sa_dtag.schemas.governance import (
    ExperimentalVariant,
    PolicyRule,
)


class PolicyCatalogue(BaseContract):

    catalogue_id: Identifier

    catalogue_version: Identifier

    rules: Annotated[
        tuple[PolicyRule, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_unique_rules(self):

        identifiers = [
            rule.rule_id
            for rule in self.rules
        ]

        if len(identifiers) != len(set(identifiers)):

            raise ValueError(
                "Duplicate policy catalogue rule identifiers"
            )

        return self


class PolicyCatalogueReference(BaseContract):

    catalogue_id: Identifier

    catalogue_version: Identifier


class PolicyVariantConfiguration(BaseContract):

    policy_set_id: Identifier

    policy_set_version: Identifier

    variant: ExperimentalVariant

    catalogues: Annotated[
        tuple[PolicyCatalogueReference, ...],
        Field(min_length=1),
    ]

    @model_validator(mode="after")
    def validate_unique_catalogues(self):

        identifiers = [
            reference.catalogue_id
            for reference in self.catalogues
        ]

        if len(identifiers) != len(set(identifiers)):

            raise ValueError(
                "Duplicate policy catalogue references"
            )

        return self
