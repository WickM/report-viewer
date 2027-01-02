# Reveal.js slides

`format: "revealjs"` turns Markdown into a presentation. A line with `---` starts a new slide. The report title is shown on the first slide.

```markdown
First slide

---

# Slide 2
- Point 1
- Point 2
```

To show list items one after another, start them with `. ` (the dot stays visible):

```markdown
- . Point 1
- . Point 2
```

Not supported: vertical slides, front matter, speaker notes. Do not use `---` inside a code block; it splits the slide.

## Shortcuts

| Key | Action |
|---|---|
| `→` / `Space`, `←` | Next, previous slide |
| `Home` / `End` | First, last slide |
| `F` | Full screen |
| `Esc` / `O` | Overview |
| `B` | Black screen |
| `Ctrl+F` | Search |
| `?` | All shortcuts |

## Publish

```bash
curl -s -X POST http://localhost:8765/api/publish \
  -H "Content-Type: application/json" \
  -d '{"title":"Presentation","format":"revealjs","content":"# Slide 1\n\n---\n\n# Slide 2"}'
```
