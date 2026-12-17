"""One agent reply, judged against the reads of its question.

``Answer`` parses the reply, applies the contract to every citation, and says
what the agent must fix, which the loop sends back until the reply passes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

from meddataos.core.verifier import discrepancies, schema, units
from meddataos.core.verifier.contract import Contract
from meddataos.core.verifier.paths import path_key

# An agent's name, and so the front of its finding ids (dicom.1). Agent files are
# held to it when they load: ids of a name it does not match could not be told
# from ordinary markers, and a made-up one would pass.
AGENT_NAME = r"[a-z][a-z0-9_]{0,31}"


class Answer:
    """One agent reply, judged against the files opened for its question.

    ``findings`` are the ids of what specialists found for this question. A
    citation the server spliced in for one of them was checked when the
    specialist answered and is not judged again.
    """

    _UNSET = object()
    _FINDING_ID = re.compile(rf"({AGENT_NAME})\.\d+")

    # -----------------------------------------------------------------------
    # Judgment
    # -----------------------------------------------------------------------

    def __init__(
        self,
        text: str,
        opened: list[dict],
        known: list[dict],
        calls: dict[str, dict] | None = None,
        findings: frozenset[str] = frozenset(),
        every_citation: bool = False,
        unsupported: Mapping[str, str] | None = None,
        said: Mapping[str, str] | None = None,
        quote_numbers: bool = False,
        check_numbers: bool = True,
    ) -> None:
        """Keep the reply and the files opened while it was written.

        ``every_citation`` refuses a reply when any of its own citations is
        unusable. The page shows every citation of the final answer, so one that
        fails must not ride along with one that passes. A subagent's reply is
        judged without it: its unusable citations are dropped from its findings.

        ``unsupported`` is why a citation's quotes do not support the sentence
        that cites them, by marker, as ``support.check`` judged. Such a citation
        is unusable like one the contract refuses.

        ``said`` is each finding's text, as its agent wrote it, by finding id. A
        sentence citing a finding may give the numbers that text gives, or that
        the finding's citation holds, and no others.

        ``quote_numbers`` refuses a reply with ``quote_number_problem``: a sentence
        citing a note whose numbers are not in its quotes. Without it, the server
        can still log that problem.

        ``check_numbers`` runs sentence-level number provenance and unit checks
        (default on; set False only for evaluation ablations).
        """
        self.text = text.strip()
        self.opened = opened
        self.known = known
        self.calls = calls or {}
        self.findings = findings
        self.every_citation = every_citation
        self.unsupported = dict(unsupported or {})
        self.said = dict(said or {})
        self.quote_numbers = quote_numbers
        self.check_numbers = check_numbers
        self._problem = self._UNSET
        self._quote_problem: object = self._UNSET

    @property
    def problem(self) -> str | None:
        """What is wrong with this reply, or None when it may be shown."""
        if self._problem is self._UNSET:
            found = self._find_problem()
            self._problem = found
            return found

        return self._problem if isinstance(self._problem, str) else None

    @property
    def quote_number_problem(self) -> str | None:
        """A sentence citing a note that gives a number its quotes do not hold.

        Its other citations count too: a number may come from a table read or a
        finding the same sentence cites. Only citations that are usable count.
        """
        if self._quote_problem is self._UNSET:
            self._quote_problem = self._find_quote_problem()

        return self._quote_problem if isinstance(self._quote_problem, str) else None

    def _find_quote_problem(self) -> str | None:
        try:
            parsed = json.loads(self.text)
        except json.JSONDecodeError:
            return None

        if not isinstance(parsed, dict):
            return None

        response, citations = parsed.get("response"), parsed.get("citations")

        if not isinstance(response, str) or not isinstance(citations, list):
            return None

        trusted = [item for item in citations if self._is_finding(item)]
        held = self._finding_holdings(trusted)
        quoted = self._quote_holdings(
            [item for item in citations if not self._is_finding(item)], response
        )
        return Contract.quoted_numbers_problem(
            response, self.calls, {**held, **quoted}, quoted
        )

    def _quote_holdings(self, own: list, response: str) -> dict[str, list]:
        """What each usable citation of a note or of header fields holds."""
        holdings: dict[str, list] = {}

        for item in own:
            if not isinstance(item, dict) or not isinstance(item.get("cite"), str):
                continue

            call = self.calls.get(item["cite"])

            if not isinstance(call, dict):
                continue

            quoted = isinstance(call.get("span"), dict) and item.get("evidence")
            read_fields = bool((call.get("dicom") or {}).get("metadata"))

            if not (quoted or read_fields):
                continue

            if Contract.citation_problem(
                item, response, self.calls, self._web_paths()
            ) or self._support_problem(item):
                continue

            holdings[item["cite"]] = discrepancies.holding(
                discrepancies.record_of(item, call)
            )

        return holdings

    def correction(self) -> str:
        """What the agent is told when this reply is refused."""
        if not self.opened and (self.problem or "").startswith("You opened no files"):
            return f"The server refused that answer. {self.problem}"

        text = (
            f"The server refused that answer. {self.problem} "
            "Send only one JSON object, with no sentences before or after it. "
            f"{Contract.RULE} Example: {json.dumps(Contract.EXAMPLE)}"
        )

        if self.calls:
            shown = ", ".join(
                f"{token}={self._command(call)}" for token, call in self.calls.items()
            )
            text += " Tool results: " + shown

        fetched = {path_key(call.get("web_path")) for call in self.calls.values()}
        names = [
            item["web_path"]
            for item in self.opened
            if path_key(item.get("web_path")) not in fetched
        ]

        if names:
            text += " Opened files: " + ", ".join(names)

        if self.findings:
            text += (
                " Findings you can cite by id, such as [cite:"
                + sorted(self.findings)[0]
                + "]: "
                + ", ".join(sorted(self.findings))
                + ". A finding needs no entry in citations."
            )

        return text

    @staticmethod
    def _command(call: dict) -> str:
        raw = call.get("arguments")
        arguments = raw if isinstance(raw, dict) else {}
        detail = " ".join(f"{key}={value}" for key, value in arguments.items())
        return f"{call.get('tool', '')} {detail}".strip()

    def _find_problem(self) -> str | None:
        if (
            not self.opened
            and not self.findings
            and "[cite:" not in self.text
            and '"citations"' not in self.text
        ):
            if self._is_json_object():
                return (
                    "You opened no files, so answer the user in plain text, not JSON."
                )
            return None

        try:
            parsed = json.loads(self.text)
        except json.JSONDecodeError:
            if "{" in self.text:
                return (
                    "The reply has text outside the JSON object, "
                    "or the JSON is invalid."
                )
            if self.findings and not self.opened:
                return (
                    "The reply cites nothing, but specialists returned findings. "
                    "Put [cite:<finding id>] after the words each finding supports."
                )
            return (
                "The reply is plain text, but files were opened, so it must be the "
                "citation JSON."
            )

        if not isinstance(parsed, dict):
            return "The reply must be a JSON object."

        response = parsed.get("response")
        citations = parsed.get("citations")

        if not isinstance(response, str) or not isinstance(citations, list):
            keys = ", ".join(parsed) or "none"
            return (
                'The JSON needs a "response" string and a "citations" list. '
                f"It has keys: {keys}."
            )

        if not Contract.has_marker(response):
            return "The response has no [cite:id] markers."

        trusted = [item for item in citations if self._is_finding(item)]
        own = [item for item in citations if not self._is_finding(item)]

        for item in own:
            if not isinstance(item, dict):
                continue

            handle = item.get("cite")
            call = self.calls.get(handle) if isinstance(handle, str) else None
            shape = schema.shape_problem(item, call)

            if shape:
                return shape

        problems = [
            Contract.citation_problem(item, response, self.calls, self._web_paths())
            or self._support_problem(item)
            for item in own
        ]

        if not trusted and (not own or all(problems)):
            found = "; ".join(item for item in problems if item) or "the list is empty"
            return f"No citation is usable: {found}."

        unusable = [item for item in problems if item]

        if self.every_citation and unusable:
            return (
                f"Every citation must be usable: {'; '.join(unusable)}. Fix it, "
                "or drop it with the words it supports."
            )

        return (
            self._unknown_finding(response, own)
            or Contract.marker_problem(response)
            or (
                Contract.sentence_numbers_problem(
                    response, self.calls, self._finding_holdings(trusted)
                )
                if self.check_numbers
                else None
            )
            or (units.problem(response, self.calls) if self.check_numbers else None)
            or (self.quote_number_problem if self.quote_numbers else None)
            or discrepancies.problem(
                parsed.get("discrepancies"), self._records(trusted, own, problems)
            )
        )

    def _records(
        self, trusted: list, own: list, problems: list[str | None]
    ) -> dict[str, list]:
        """What each usable citation holds, by the marker that names it."""
        records = {
            str(item["id"]): discrepancies.record_of(item)
            for item in trusted
            if isinstance(item, dict) and item.get("id")
        }

        for item, unusable in zip(own, problems, strict=True):
            if unusable or not isinstance(item, dict):
                continue

            handle = item.get("cite")
            call = self.calls.get(handle) if isinstance(handle, str) else None
            marker = str(handle or item.get("id"))
            records[marker] = discrepancies.record_of(item, call)

        return records

    def _finding_holdings(self, trusted: list) -> dict[str, list]:
        """What each cited finding holds that a number in a sentence may come from.

        Its checked citation (cells, quotes, a computed result, header fields),
        and the sentences its agent wrote, without their markers.
        """
        holdings: dict[str, list] = {}

        for item in trusted:
            if not isinstance(item, dict) or not item.get("id"):
                continue

            finding_id = str(item["id"])
            text = Contract._MARKER.sub(" ", self.said.get(finding_id, ""))
            holdings[finding_id] = discrepancies.holding(
                [*discrepancies.record_of(item), text]
            )

        return holdings

    def _is_finding(self, citation: object) -> bool:
        return isinstance(citation, dict) and citation.get("finding") in self.findings

    def problem_of(self, citation: object, response: str) -> str | None:
        """Why this one citation cannot back the reply, or None.

        A reply passes when any citation in it is usable, so one that passed can
        still hold a citation that is not.
        """
        if not isinstance(citation, dict):
            return "a citation is not an object"

        handle = citation.get("cite")
        call = self.calls.get(handle) if isinstance(handle, str) else None
        return (
            schema.shape_problem(citation, call)
            or Contract.citation_problem(
                citation, response, self.calls, self._web_paths()
            )
            or self._support_problem(citation)
        )

    def _support_problem(self, citation: object) -> str | None:
        """Why this citation's quotes do not support its sentence, or None."""
        if not isinstance(citation, dict):
            return None

        marker = citation.get("cite") or citation.get("id")
        return self.unsupported.get(str(marker)) if marker else None

    def _unknown_finding(self, response: str, own: list) -> str | None:
        """A marker shaped like a finding id that no specialist returned."""
        specialists = {name.split(".", 1)[0] for name in self.findings}
        named = {
            str(item.get("cite") or item.get("id"))
            for item in own
            if isinstance(item, dict)
        }

        for marker in Contract._MARKER.findall(response):
            match = self._FINDING_ID.fullmatch(marker)

            if (
                match
                and match.group(1) in specialists
                and marker not in self.findings
                and marker not in named
            ):
                return (
                    f"[cite:{marker}] is not a finding. "
                    f"Findings: {', '.join(sorted(self.findings))}."
                )

        return None

    def _is_json_object(self) -> bool:
        try:
            return isinstance(json.loads(self.text), dict)
        except json.JSONDecodeError:
            return False

    def _web_paths(self) -> dict[str, str]:
        """Files a citation may name with web_path.

        A fetched file must use its cite token.
        """
        fetched = {path_key(call.get("web_path")) for call in self.calls.values()}
        source = self.opened or self.known

        if self.findings and not self.opened:
            # Specialists read the files. The router cites their findings, not a
            # file it did not open.
            source = []

        return {
            path_key(item.get("web_path")): item["web_path"]
            for item in source
            if isinstance(item.get("web_path"), str)
            and path_key(item.get("web_path")) not in fetched
        }
