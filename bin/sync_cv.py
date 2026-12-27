"""Generate academic homepage data from CV.pdf before building the site."""

import argparse
import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
HEADINGS = (
    "INTRODUCTION", "EDUCATION", "RESEARCH", "OPEN SOURCE", "SKILLS",
    "EXPERIENCE", "AWARDS", "PROFESSIONAL SERVICE", "TEACHING EXPERIENCE",
)
LABELS = re.compile(r"\[(paper|code|demo)\]")
VENUE = re.compile(r"^(.+?)\s+((?:19|20)\d{2})(?:\s+(.*))?$")
VENUE_DATE = re.compile(r"^(?:19|20)\d{2}(?:\s+.*)?$")
ROLE = re.compile(r"^(.*?)(?:,\s*UW–Madison)?:\s*(.+)$")
AWARD_END = re.compile(r"\b(?:19|20)\d{2}$")
EXPERIENCE_REPOSITORIES = {
    "SAEBase for LLM Evaluation": "https://github.com/OpenSAE/SAEBase",
    "Evaluating Research Agents": "https://github.com/OpenSAE/EverResearch",
}
EXPERIENCE_DATASETS = {
    "SAEBase for LLM Evaluation": "https://huggingface.co/datasets/OpenSAE/SAEBase-Evaluation",
}
SUPPLEMENTAL_PAPERS = {
    "Spatial Phenotyping Linking Single Cell Genomics to Disease Pathology through Joint Deep Representation Learning":
        "https://www.researchgate.net/publication/410657317_Spatial_phenotyping_linking_single_cell_genomics_to_disease_pathology_through_joint_deep_representation_learning_phenoSPA_phenotypic_SPatial_Association_of_single_cells_Data",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def normalize(text):
    return " ".join(text.split())


def sections(reader):
    source = "\n".join(page.extract_text(extraction_mode="layout") for page in reader.pages)
    parts = re.split(r"^(" + "|".join(HEADINGS) + r")[ \t]*$", source, flags=re.M)
    require(tuple(parts[1::2]) == HEADINGS, "CV sections are missing, duplicated, or out of order")
    return {key: [s for s in body.splitlines() if s.strip() and not s.lstrip().startswith("* ")]
            for key, body in zip(parts[1::2], parts[2::2])}


def annotated_links(reader):
    paper_links, project_links = [], {}
    for page in reader.pages:
        links = []
        page_paper_links = []
        for ref in page.get("/Annots", []):
            entry = ref.get_object()
            url = str((entry.get("/A") or {}).get("/URI", ""))
            parsed = urlsplit(url)
            if parsed.scheme in {"http", "https"} and parsed.hostname:
                links.append((tuple(map(float, entry["/Rect"])), url))

        def visit(text, cm, tm, *_):
            label = text.strip()
            if not label:
                return
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            for (left, bottom, right, top), url in links:
                if left - 0.5 <= x < right and bottom <= y < top:
                    match = LABELS.fullmatch(label)
                    if match:
                        page_paper_links.append((x, y, match[1], url))
                    else:
                        project_links[label] = url
                    break

        page.extract_text(visitor_text=visit)
        # PDF content can be edited out of visual order. Read the labels by row, then column.
        page_paper_links.sort(key=lambda link: (-round(link[1], 1), link[0]))
        paper_links.extend((label, url) for _, _, label, url in page_paper_links)
    return iter(paper_links), project_links


def grouped_lines(lines, starts):
    groups = []
    for line in lines:
        if starts(line):
            groups.append([])
        require(groups, f"Unexpected CV text before the first entry: {line.strip()}")
        groups[-1].append(line)
    require(groups, "CV section has no entries")
    return groups


def column(line):
    return re.split(r"\s{2,}", line.strip(), maxsplit=1)


def paper_blocks(lines):
    # The earlier template puts the full venue on the right. The newer one
    # puts the venue and date on separate lines on the left.
    def venue_at(index):
        if index >= len(lines):
            return False
        fields = column(lines[index])
        return len(fields) == 2 and bool(VENUE_DATE.fullmatch(fields[0]))

    starts = []
    for index, line in enumerate(lines):
        fields = column(line)
        if len(fields) == 2 and (VENUE.fullmatch(fields[1]) or venue_at(index + 1)):
            starts.append(index)
    require(starts and starts[0] == 0, "Cannot identify the first paper in a research section")
    for start, end in zip(starts, [*starts[1:], len(lines)]):
        left, right = column(lines[start])
        if venue_at(start + 1):
            date, continuation = column(lines[start + 1])
            yield right, f"{left} {date}", [continuation, *lines[start + 2:end]]
        else:
            yield left, right, lines[start + 1:end]


def publications_from(lines, links):
    groups, papers = [], []
    for group in grouped_lines(lines, lambda line: line == line.lstrip()):
        title, *entries = group
        category = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        items = []
        for first, venue, body in paper_blocks(entries):
            match = VENUE.fullmatch(venue)
            require(match, f"Cannot identify the venue for {first}")
            authors_at = next((i for i, line in enumerate(body) if "Haotian Ma" in line), -1)
            require(authors_at >= 0, f"Cannot identify the author line for {first}")
            paper_title = normalize(" ".join([first, *body[:authors_at]]))
            author_line = body[authors_at]
            labels = LABELS.findall(author_line)
            authors = normalize(LABELS.sub("", author_line))
            description_lines = body[authors_at + 1:]
            first_line = column(description_lines[0]) if description_lines else []
            decision_pending = len(first_line) == 2 and first_line[0] == "Decision Pending"
            if decision_pending:
                venue = f"{venue} · Decision Pending"
                description_lines[0] = first_line[1]
            description = normalize(" ".join(description_lines))
            require(authors and description, f"Incomplete paper entry: {paper_title}")
            badge = "submitted" if decision_pending or match[3] == "Submission" else match[1].lower()
            paper = dict(title=html.escape(paper_title), authors=html.escape(authors),
                         venueFull=html.escape(venue), category=category, year=int(match[2]),
                         badge=badge, venueBadge=html.escape(venue), description=html.escape(description))
            for label in labels:
                linked = next(links, None)
                require(linked and linked[0] == label, f"Missing or mismatched {label} link for {paper_title}")
                paper[label] = html.escape(linked[1], quote=True)
            if "paper" not in paper and paper_title in SUPPLEMENTAL_PAPERS:
                paper["paper"] = SUPPLEMENTAL_PAPERS[paper_title]
            papers.append(paper)
            items.append(dict(title=paper["title"], aside=paper["venueFull"],
                              lines=[dict(text=paper["authors"], em=True)], points=[paper["description"]]))
        groups.append(dict(title=html.escape(title), category=category, items=items))
    require(next(links, None) is None, "Unmatched paper hyperlink in the CV")
    return groups, papers


def positions(lines):
    entries = []
    for block in grouped_lines(lines, lambda line: len(column(line)) == 2 and "," in column(line)[1]):
        title, location = column(block[0])
        require(len(block) >= 2 and len(column(block[1])) == 2, f"Missing date for {title}")
        role, date = column(block[1])
        remainder = [s.strip() for s in block[2:]]
        details = [s for s in remainder if s.startswith(("Advisor:", "Advisors:"))]
        role = normalize(" ".join([role, *(s for s in remainder if s not in details)]))
        entries.append(dict(title=html.escape(title), aside=html.escape(date),
                            lines=[dict(text=html.escape(s)) for s in (location, role)],
                            points=[html.escape(s) for s in details]))
    return entries


def labeled_entries(lines, links=None, *, list_items=False):
    entries = []
    for block in grouped_lines(lines, lambda line: ":" in line):
        label, body = normalize(" ".join(block)).split(":", 1)
        heading = html.escape(label)
        if links:
            name = label.removeprefix("Founder of ").removeprefix("Owner of ")
            if url := links.get(name):
                heading = heading.removesuffix(html.escape(name)) + (
                    f'<a href="{html.escape(url, quote=True)}">{html.escape(name)}</a>'
                )
        body = html.escape(body.strip())
        if list_items:
            entries.append(dict(title=heading, muted=body))
        else:
            entries.append(dict(html=f"<strong>{heading}:</strong> {body}"))
    return entries


def awards_from(lines):
    awards, pending = [], []
    for line in lines:
        pending.append(line)
        if AWARD_END.search(normalize(line)):
            awards.append(dict(html=html.escape(normalize(" ".join(pending)))))
            pending = []
    require(awards and not pending, "Could not read all CV awards")
    return awards


def resume_papers(reader, selected, submissions):
    page = reader.pages[0]
    boundaries = {}

    def visit(text, cm, tm, *_):
        label = text.strip()
        if label in {"UBLICATIONS", "KILLS", "XPERIENCE"}:
            boundaries[label] = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]

    page.extract_text(visitor_text=visit)
    lower, upper = boundaries.get("KILLS", boundaries["XPERIENCE"]), boundaries["UBLICATIONS"]
    annotations = []
    for reference in page.get("/Annots", []):
        item = reference.get_object()
        left, bottom, *_ = map(float, item["/Rect"])
        url = str((item.get("/A") or {}).get("/URI", ""))
        if lower < bottom < upper and urlsplit(url).scheme == "https":
            annotations.append((-bottom, left, url))
    urls = iter(url for _, _, url in sorted(annotations))
    sentence_end = re.compile(r"(?:, ((?:19|20)\d{2})|Under Review)\.((?: \[(?:PDF|Code|LessWrong)\])*)\s*(?:\n|$)")
    groups = [
        dict(title="Selected Publications", category="selected-publications"),
        dict(title="Peer Review Submissions", category="peer-review-submissions"),
    ]
    papers = []
    for group, source in zip(groups, (selected, submissions), strict=True):
        source = source.strip()
        start = 0
        for match in sentence_end.finditer(source):
            entry = normalize(source[start:match.start()])
            authors, content = entry.split(". ", 1)
            title, _, venue = content.rpartition(".")
            title, venue = title.strip(), venue.strip().removeprefix("In ")
            require(authors and title, f"Missing publication information: {entry}")
            year = int(match[1]) if match[1] else None
            if year:
                abbreviation = re.search(r"\(([A-Za-z]+)\)$", venue)
                badge = abbreviation[1] if abbreviation else venue
                venue_full = f"{venue}, {year}"
                venue_badge = f"{badge} {year}"
            else:
                badge, venue_full, venue_badge = "submitted", "Under Review", "Under Review"
            if authors.endswith("et al"):
                authors += "."
            paper = dict(title=html.escape(title), authors=html.escape(authors), year=year,
                         venueFull=html.escape(venue_full), badge=badge.lower(),
                         venueBadge=html.escape(venue_badge), category=group["category"])
            for label in re.findall(r"\[(PDF|Code|LessWrong)\]", match[2]):
                url = next(urls, None)
                require(url, f"Missing {label} link for {title}")
                paper[label.lower()] = html.escape(url, quote=True)
            papers.append(paper)
            start = match.end()
        require(start == len(source), f"Unparsed publication text: {source[start:]}")
    require(next(urls, None) is None, "Unmatched publication hyperlink in the CV")
    return groups, papers


def resume_experience(lines):
    experience = []
    pending = None
    for line in lines:
        fields = column(line)
        if len(fields) == 2 and "|" not in fields[0] and len(line) - len(line.lstrip()) > 3:
            pending = None
            name, role = fields
            role, _, date = role.partition(" | ")
            organization = dict(title=html.escape(name), aside=html.escape(role), items=[])
            if date:
                organization["date"] = html.escape(date)
            experience.append(organization)
        elif "|" in fields[0] and line == line.lstrip():
            name, topic = map(str.strip, fields[0].split("|", 1))
            aside = normalize(fields[1]) if len(fields) == 2 else ""
            repository = EXPERIENCE_REPOSITORIES.get(name)
            github_stat = re.match(r"^GitHub\s+([\d,]+)\b", aside) if repository else None
            if github_stat:
                aside = aside[github_stat.end():].lstrip()
            dataset = EXPERIENCE_DATASETS.get(name)
            download_stat = re.fullmatch(r"Hugging Face\s+([\d,]+\+?) downloads", aside) if dataset else None
            if download_stat:
                aside = ""
            pending = dict(title=html.escape(name), topic=html.escape(topic),
                           aside=html.escape(aside), points=[])
            if github_stat:
                pending["github"] = dict(url=repository, stars=github_stat[1])
            if download_stat:
                pending["dataset"] = dict(url=dataset, downloads=download_stat[1])
            experience[-1]["items"].append(pending)
        else:
            require(pending is not None, f"Unexpected experience line: {line.strip()}")
            line = normalize(line)
            points = pending["points"]
            if not points or (points[-1].endswith(".") and line[0].isupper()):
                points.append(html.escape(line))
            else:
                points[-1] += " " + html.escape(line)
    return experience


def resume_layout(layout):
    parts = re.split(r"(?m)^(EDUCATION|SELECTED PUBLICATIONS|EXPERIENCE(?: \(CONT’D\))?|"
                     r"(?:TECHNICAL )?SKILLS|HONORS AND AWARDS|ACADEMIC SERVICE)[ \t]*$", layout)
    return {key: [line for line in body.splitlines() if line.strip()]
            for key, body in zip(parts[1::2], parts[2::2], strict=True)}


def resume_fields(reader):
    plain = "\n".join(page.extract_text() for page in reader.pages)
    layout = "\n".join(page.extract_text(extraction_mode="layout") for page in reader.pages)
    left = re.split(r"(?m)^SELECTED +PUBLICATIONS\s*\n", plain, maxsplit=1)[1]
    selected, submitted = re.split(r"(?m)^PEER REVIEW +SUBMISSIONS\s*\n", left, maxsplit=1)
    submitted = submitted.split("\n* Equal contribution", 1)[0]
    groups, papers = resume_papers(reader, selected, submitted)
    data = resume_layout(layout)
    education = []
    for school, degree in zip(data["EDUCATION"][::2], data["EDUCATION"][1::2], strict=True):
        name, date = column(school)
        program, advisor = column(degree)
        name, location = name.split(", ", 1)
        education.append(dict(title=html.escape(name), aside=html.escape(date),
                              lines=[dict(text=html.escape(text)) for text in (location, program)],
                              points=[html.escape(advisor)]))
    if "TECHNICAL SKILLS" in data:
        skills = [dict(html=f"<strong>{html.escape(name)}:</strong> {html.escape(body)}")
                  for name, body in map(column, data["TECHNICAL SKILLS"])]
    else:
        skills = labeled_entries(data["SKILLS"])
    services = labeled_entries(data["ACADEMIC SERVICE"], list_items=True)
    teaching = [entry for entry in services if entry["title"].startswith("Teaching Assistant")]
    experience = resume_experience(data["EXPERIENCE"] + data["EXPERIENCE (CONT’D)"])
    return dict(
        education=education, publicationGroups=groups, publications=papers,
        workExperience=experience, skills=skills, awards=awards_from(data["HONORS AND AWARDS"]),
        service=[entry for entry in services if entry not in teaching], teaching=teaching,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experience-only", action="store_true",
                        help="Update the CV link and Experience while retaining other published sections")
    args = parser.parse_args()
    pdf = ROOT / "CV.pdf"
    reader = PdfReader(pdf)
    version = hashlib.sha256(pdf.read_bytes()).hexdigest()[:12]
    fields = dict(cvUrl=f"/CV.pdf?v={version}")
    out = ROOT / "assets/landing/js/cv-data.js"
    if args.experience_only:
        layout = resume_layout("\n".join(page.extract_text(extraction_mode="layout") for page in reader.pages))
        fields["workExperience"] = resume_experience(layout["EXPERIENCE"] + layout.get("EXPERIENCE (CONT’D)", []))
        content = out.read_text(encoding="utf-8")
        for key, value in fields.items():
            replacement = f"const {key} = {json.dumps(value, indent=2, ensure_ascii=False)};"
            pattern = rf"^const {key} = .*?(?=^const |\Z)"
            content, count = re.subn(pattern, lambda _: replacement + "\n", content, flags=re.M | re.S)
            require(count == 1, f"Expected one existing homepage field: {key}")
        out.write_text(content, encoding="utf-8")
        print(f"Updated {len(fields['workExperience'])} experience entries and the CV link ({version})")
        return
    if "SELECTED PUBLICATIONS" in reader.pages[0].extract_text(extraction_mode="layout"):
        fields.update(resume_fields(reader))
    else:
        data = sections(reader)
        paper_links, _ = annotated_links(reader)
        research, papers = publications_from(data["RESEARCH"], paper_links)
        fields.update(
            education=positions(data["EDUCATION"]), publicationGroups=research, publications=papers,
            skills=labeled_entries(data["SKILLS"]), workExperience=positions(data["EXPERIENCE"]),
            awards=awards_from(data["AWARDS"]), service=labeled_entries(data["PROFESSIONAL SERVICE"], list_items=True),
            teaching=labeled_entries(data["TEACHING EXPERIENCE"], list_items=True),
        )
    fields["publications"].sort(key=lambda paper: paper["badge"] != "submitted")
    out.write_text("// Generated from CV.pdf by bin/sync_cv.py.\n" + "".join(
        f"const {key} = {json.dumps(value, indent=2, ensure_ascii=False)};\n"
        for key, value in fields.items()
    ), encoding="utf-8")
    print(f"Generated {len(fields['publications'])} papers from CV.pdf ({version})")


if __name__ == "__main__":
    main()
