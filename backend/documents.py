"""Small versioned section index for the two approved business documents."""

import re
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from backend import tables as t
from backend.db import Connection, connect, insert_missing
from backend.models import (
    DocumentSection,
    SectionInput,
    SectionMatch,
    SectionRead,
    SectionReference,
)
from backend.records import active_run, lock_claim, required


def split_sections(document: str, text: str) -> list[DocumentSection]:
    """Preserve numbered headings, body text and whitespace exactly."""
    version = re.search(r"^Version (\d+\.\d+)", text, re.MULTILINE)
    if version is None:
        raise ValueError("Document version is missing.")
    headings = list(re.finditer(r"^## (\d+)\. (.+)$", text, re.MULTILINE))
    return [
        DocumentSection.model_validate(
            {
                "document": document,
                "version": version[1],
                "section": int(match[1]),
                "heading": match[0],
                "text": text[
                    match.start() : headings[index + 1].start()
                    if index + 1 < len(headings)
                    else len(text)
                ],
            }
        )
        for index, match in enumerate(headings)
    ]


def load(connection: Connection, data: Path) -> None:
    """Read only the wording/manual allowlist and backend instructions."""
    for document, filename in (
        ("wording", "policy_wording.md"),
        ("manual", "claims_manual.md"),
    ):
        sections = split_sections(document, (data / filename).read_text())
        for section in sections:
            insert_missing(connection, t.document_sections, section.model_dump())
        save_setting(
            connection, f"{document}_version", {"version": sections[0].version}
        )
    for key, filename in (
        ("instructions", "instructions.md"),
        ("queue_instructions", "queue_instructions.md"),
    ):
        save_setting(
            connection, key, {"text": Path(__file__).with_name(filename).read_text()}
        )


def save_setting(connection: Connection, key: str, value: dict) -> None:
    insert_missing(connection, t.settings, {"key": key, "payload": value})
    connection.execute(
        t.settings.update().where(t.settings.c.key == key).values(payload=value)
    )


def current_sections():
    return select(t.document_sections).join(
        t.settings,
        (t.settings.c.key == t.document_sections.c.document + "_version")
        & (
            t.settings.c.payload["version"].as_string() == t.document_sections.c.version
        ),
    )


def headings(document: str) -> list[SectionReference]:
    with connect() as connection:
        rows = connection.execute(
            current_sections()
            .where(t.document_sections.c.document == document)
            .order_by(t.document_sections.c.section)
        ).fetchall()
        if not rows:
            raise HTTPException(404, "Document not found.")
        return [SectionReference.model_validate(row) for row in rows]


def search(query: str) -> list[SectionMatch]:
    terms = query.lower().split()
    if not terms:
        return []
    with connect() as connection:
        rows = connection.execute(
            current_sections().order_by(
                t.document_sections.c.document, t.document_sections.c.section
            )
        ).fetchall()
    matches = []
    for row in rows:
        content = row["text"].lower()
        if all(term in content for term in terms):
            offset = max(0, content.index(terms[0]) - 60)
            matches.append(
                SectionMatch.model_validate(
                    {**row, "snippet": row["text"][offset : offset + 300]}
                )
            )
    return matches[:20]


def read(claim_id: str, run_id: UUID, request: SectionInput) -> SectionRead:
    with connect() as connection:
        lock_claim(connection, claim_id)
        active_run(connection, claim_id, run_id)
        section = required(
            connection.execute(
                current_sections().where(
                    t.document_sections.c.document == request.document,
                    t.document_sections.c.section == request.section,
                )
            ).fetchone(),
            "Section",
        )
        row = connection.execute(
            t.section_reads.insert()
            .values(claim_id=claim_id, run_id=run_id, **section)
            .returning(t.section_reads)
        ).fetchone()
        return SectionRead.model_validate(row)


def reads(claim_id: str) -> list[SectionRead]:
    with connect() as connection:
        lock_claim(connection, claim_id)
        return [
            SectionRead.model_validate(row)
            for row in connection.execute(
                select(t.section_reads)
                .where(t.section_reads.c.claim_id == claim_id)
                .order_by(t.section_reads.c.id)
            ).fetchall()
        ]
