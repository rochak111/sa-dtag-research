"""Load validated synthetic domain configuration files."""

from pathlib import Path

import yaml

from sa_dtag.schemas.domain import (
    DomainConfiguration,
    FeedbackCatalogue,
    LoadedDomainConfiguration,
)


class UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader rejecting duplicate mapping keys."""

    def construct_mapping(self, node, deep=False):

        self.flatten_mapping(node)

        mapping = {}

        for key_node, value_node in node.value:

            key = self.construct_object(
                key_node,
                deep=deep,
            )

            if not isinstance(key, str):
                raise ValueError(
                    "Configuration mapping keys must be strings."
                )

            if key in mapping:
                raise ValueError(
                    f"Duplicate YAML key: {key}"
                )

            mapping[key] = self.construct_object(
                value_node,
                deep=deep,
            )

        return mapping


def load_yaml_mapping(path: str | Path) -> dict:

    path = Path(path)

    with path.open(
        "r",
        encoding="utf-8",
    ) as file:

        document = yaml.load(
            file,
            Loader=UniqueKeyLoader,
        )

    if not isinstance(document, dict):
        raise ValueError(
            "Configuration must contain a YAML mapping."
        )

    return document


def load_domain_configuration(
    domain_path: str | Path,
    feedback_path: str | Path,
) -> LoadedDomainConfiguration:

    domain = DomainConfiguration.model_validate(
        load_yaml_mapping(domain_path)
    )

    feedback_catalogue = FeedbackCatalogue.model_validate(
        load_yaml_mapping(feedback_path)
    )

    return LoadedDomainConfiguration(
        domain=domain,
        feedback_catalogue=feedback_catalogue,
    )
