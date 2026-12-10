"""Custom import-linter contract for the module boundary rules (spec section 6.2).

A domain module may import another domain module only through that module's public submodules
(service.py, schemas.py): never its models, router or anything else. Imports inside one
module are unrestricted. The built-in contract types cannot express "except within the same
module" for every module at once, hence this one.
"""

from __future__ import annotations

from typing import Any

import grimp
from importlinter import Contract, ContractCheck, fields, output


class ModuleBoundariesContract(Contract):
    """Configuration options:

    - modules_package: the package that holds the domain modules, e.g. app.modules.
    - public_submodules: submodule names other modules may import, e.g. service, schemas.
    """

    type_name = "module_boundaries"

    modules_package = fields.StringField()
    public_submodules = fields.ListField(subfield=fields.StringField())

    def check(self, graph: grimp.ImportGraph, verbose: bool) -> ContractCheck:
        prefix = f"{self.modules_package}."
        public = {str(name) for name in self.public_submodules}
        violations: list[dict[str, Any]] = []

        for importer in sorted(graph.modules):
            if not importer.startswith(prefix):
                continue
            importer_domain = importer[len(prefix) :].split(".")[0]
            for imported in sorted(graph.find_modules_directly_imported_by(importer)):
                if not imported.startswith(prefix):
                    continue
                parts = imported[len(prefix) :].split(".")
                if parts[0] == importer_domain:
                    continue
                if len(parts) == 2 and parts[1] in public:
                    continue
                details = graph.get_import_details(importer=importer, imported=imported)
                violations.append(
                    {
                        "importer": importer,
                        "imported": imported,
                        "lines": [d["line_number"] for d in details],
                    }
                )

        return ContractCheck(kept=not violations, metadata={"violations": violations})

    def render_broken_contract(self, check: ContractCheck) -> None:
        for violation in check.metadata["violations"]:
            lines = ", ".join(f"l.{n}" for n in violation["lines"]) or "?"
            output.print_error(
                f"{violation['importer']} imports {violation['imported']} ({lines}): "
                "use that module's service.py or schemas.py instead.",
                bold=False,
            )
            output.new_line()
