"""Render a share message without empty platform labels or unrelated links."""
from string import Formatter


def render_existing_shares(template, title, links):
    urls = {drive: list(dict.fromkeys(row['url'] for row in links if row['drive'] == drive))
            for drive in ('baidu', 'quark')}
    values = {'title': title, 'progress': '',
              **{drive + '_url': '\n'.join(items) for drive, items in urls.items()}}
    lines, represented, title_present = [], set(), False
    for line in template.splitlines():
        fields = {field for _, field, _, _ in Formatter().parse(line) if field is not None}
        platforms = {field[:-4] for field in fields if field in ('baidu_url', 'quark_url')}
        if any(not urls[drive] for drive in platforms):
            # A mixed line can contain a populated and an empty platform. Drop
            # that line and append its available URLs below with proper labels.
            continue
        rendered = line.format(**values)
        represented.update(platforms)
        title_present |= 'title' in fields
        if rendered.strip() or (lines and lines[-1].strip()):
            lines.append(rendered)
    if not title_present:
        lines.insert(0, f'《{title}》')
    for drive, label in (('baidu', '百度网盘'), ('quark', '夸克网盘')):
        if drive not in represented:
            lines.extend(f'{label}：{url}' for url in urls[drive])
    return '\n'.join(lines).strip()
