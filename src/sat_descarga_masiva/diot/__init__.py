"""`diot` — the DIOT draft as data, its versioned layout, and the gate that guards it (§9).

Pure: the ledger's RECIBIDO projection in, a `DiotProjection` out, and — only through a
versioned `DiotLayoutProfile` — the pipe-delimited bytes a person uploads. §9 makes the layout a
*profile*, not code: the file's field order, widths, encoding and delimiter are data with a
`source_document`, so a layout can be checked against the document it came from.

The modules keep three responsibilities apart: `catalogs` (the SAT's closed code lists, verbatim
and with provenance), `representability` (the gate — what a profile can and cannot hold, one
stable refusal code per condition), and `render` (the serializer — encoding, delimiter, terminator,
and no trailing pipe). Nothing here re-reads a CFDI, and nothing reclassifies an accounting fact.
"""
