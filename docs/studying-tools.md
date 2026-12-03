# How we study a tool before building our own

When another tool does something we want, such as an inspector that renders MCP App views, we take it apart before we build our own version. The method follows [REA (Reverse Engineer Anything)](https://github.com/morluto/rea): inspect what ships, keep the evidence, and build a version designed for our standards.

## Rules

1. **Only what we may study.** Published packages and apps we're licensed to run, read from the copy we installed. Note the licence first. We take ideas and designs, never code: we write our own.
2. **Official sources.** Get the tool from its official repository or registry, pinned to an exact version, and record which version you studied.
3. **Read before running.** Static reading first: the package files, with bounded searches, never a whole bundle at once. Run the tool only when a question can't be answered statically, against invented data or a developer instance, never production.
4. **Observations, inferences and unknowns stay separate.** Every conclusion cites its evidence (a file and a short quote, or a REA Evidence ID) and a confidence: *verified* (seen in the code), *likely*, or *inferred*. Say "not determined" rather than guess. A search that found nothing is bounded: say where you looked.
5. **A findings ledger.** One entry per conclusion: the claim, the evidence, the confidence, and what's still unknown. Before you finish, mark each question you set out to answer as answered, partly answered or unresolved.
6. **A skeptic for anything that matters.** A second reader re-checks the findings that decide something, such as what data leaves the machine, and tries to refute each one. Only what survives goes into our docs.
7. **Keep, leave, then design.** Turn the ledger into two lists: what we keep (a good idea, with the finding behind it) and what we leave (with the reason). Then write the design, keeping observed behaviour and our own choices apart, and check it against our standards ([MCP Apps](mcp-apps.md), [directory compliance](directory-compliance.md)).
8. **Discuss before building.** The design is a proposal until the maintainer agrees to it.

## Security findings

A finding that exposes users of the tool we studied (a leak, a missing check) goes to that tool's maintainers through their security policy before it appears in our public docs. Until then our docs give only the practical advice ("don't run it on a shared machine"), not the details.

## Where results go

- **Public docs** get what users need: what the tool does with their data, the advice that follows, and the date and version we studied.
- **The findings ledger and design proposal** stay with the maintainer until they decide where to keep them.

## Tools

- **REA** (`npx -y rea-agents@<version>`, MIT): `analyze-javascript-application` maps a JavaScript application's modules, child processes, configuration reads and unknowns, and saves its evidence locally. It meets our [development tool bar](mcp-apps.md#tools-we-use-to-build-this): it runs locally, and we found no analytics in its source. Run it from a directory outside the target, with absolute paths.
- **Plain reading**: `grep` with bounded context and reads by offset, for the questions a structural analysis leaves open.
