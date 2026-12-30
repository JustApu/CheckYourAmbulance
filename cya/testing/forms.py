"""The links and forms of a page as a browser follows and sends them (issue #845).

A test that posts values of its own misses a page that shows a wrong hidden value, or no form at
all for a step. Here every value comes from the page, and the test types only what a person types.
"""

from html.parser import HTMLParser
from urllib.parse import urljoin


class Form:
    def __init__(self, action):
        self.action = action
        self.fields = []  # [name, value] in the page's order
        self.buttons = []  # the words on its buttons that can be pressed

    def count(self, name):
        return sum(field[0] == name for field in self.fields)

    def type_in(self, name, value, nth=0):
        """Type into the ``nth`` field of that name; -1 is the last."""
        [field for field in self.fields if field[0] == name][nth][1] = str(value)

    def data(self):
        sent = {}
        for name, value in self.fields:
            sent.setdefault(name, []).append(value)
        return sent


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.form = self.field = self.options = self.button = self.link = None
        self.links = []  # (its words, where it leads)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.link = ["", attrs["href"]]
        if tag == "form":
            self.form = Form(attrs.get("action") or "")
            self.forms.append(self.form)
        if self.form is None or "disabled" in attrs:
            return
        name = attrs.get("name")
        if tag == "input" and name:
            kind = attrs.get("type", "text")
            if kind not in ("checkbox", "radio") or "checked" in attrs:
                on = "on" if kind in ("checkbox", "radio") else ""
                self.form.fields.append([name, attrs.get("value", on) or ""])
        elif tag == "textarea" and name:
            self.field = [name, ""]
            self.form.fields.append(self.field)
        elif tag == "select" and name:
            self.options = []
            self.form.fields.append([name, self.options])
        elif tag == "option" and self.options is not None:
            self.options.append((attrs.get("value", ""), "selected" in attrs))
        elif tag == "button" and attrs.get("type", "submit") == "submit":
            self.button = ""

    def handle_data(self, data):
        if self.link is not None:
            self.link[0] += data
        if self.field is not None:
            self.field[1] += data
        elif self.button is not None:
            self.button += data

    def handle_endtag(self, tag):
        if tag == "a" and self.link is not None:
            self.links.append((" ".join(self.link[0].split()), self.link[1]))
            self.link = None
        elif tag == "form":
            self.form = None
        elif tag == "textarea" and self.field is not None:
            self.field[1] = self.field[1].removeprefix("\n")
            self.field = None
        elif tag == "select" and self.options is not None:
            chosen = [value for value, selected in self.options if selected]
            self.form.fields[-1][1] = (chosen or [value for value, _ in self.options] or [""])[0]
            self.options = None
        elif tag == "button" and self.button is not None:
            self.form.buttons.append(" ".join(self.button.split()))
            self.button = None


def _read(page):
    reader = _Reader()
    reader.feed(page.content.decode())
    return reader


def link_called(page, words):
    """Where the page's link with these words leads."""
    for text, address in _read(page).links:
        if text == words:
            return address
    raise AssertionError(f"The page {page.request['PATH_INFO']} has no link {words!r}.")


def form_with(page, button, nth=0):
    """The ``nth`` form of the page that has this button."""
    found = [form for form in _read(page).forms if button in form.buttons]
    if len(found) <= nth:
        raise AssertionError(f"The page {page.request['PATH_INFO']} has no form with {button!r}.")
    return found[nth]


def press(client, page, form):
    """Send the form from its page and follow where that leads."""
    url = urljoin(page.request["PATH_INFO"], form.action)
    if not form.action and page.request.get("QUERY_STRING"):
        url = f"{url}?{page.request['QUERY_STRING']}"
    return client.post(url, form.data(), follow=True)
