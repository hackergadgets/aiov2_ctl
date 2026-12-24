# Library

A tab that lists the books on the uConsole and reads them with no network. It opens PDF, EPUB, plain text, Markdown and Kiwix (`.zim`) files.

## Set it up

1. For PDF pages and Kiwix books, add **Offline library** in **Settings > Features**, or run:

   ```bash
   sudo aiov2_ctl --install --only library
   ```

   EPUB, text and Markdown work without it.
2. Turn on **Offline library** in **Settings > Tabs**. A **Library** tab appears.

## Your books

The tab looks in `Books`, `Documents`, `Downloads` and `Kiwix` in your home folder, and in the folders the Kiwix programs use. Add another under **Folders of books** in **Settings > Tabs**. Removing a folder there leaves its files alone.

It looks up to four folders deep and lists up to 2,000 books. Hidden files are passed over. **Look again** searches for new ones, and the box at the top finds a book by its title.

The app does not download books. For Wikipedia and other whole sites, pick a file at [library.kiwix.org](https://library.kiwix.org), check its size, and save it in the `Kiwix` folder.

## Reading

- **Previous** and **Next** turn the page or part, and **Contents** lists the parts of a book that has them. Type a number in the **Page** box to jump to a page or part.
- **Smaller** and **Larger** change the size of the text, or the zoom of a PDF.
- **Dark page** and **Light page** swap the colours.
- A book opens where you left it.
- A Kiwix book has a search box. **Search titles** always works. **Search full text** needs a book that was made with a full text index.

The **Library** tile for Home shows the book you last had open. Turn it on in the **Home tiles** card in **Settings > General**.

## Limits

- The tab is bench tested. It still needs a check with very large books.
- A PDF page is shown as a picture, so its words cannot be searched or copied.
- Pictures in EPUB, Markdown and Kiwix pages are replaced by their descriptions.
- A text or Markdown book can be up to 16 MB. An EPUB whose pages are locked cannot be opened.
- Nothing in a book is run, and its links lead only to other places in the same book. Opening one never uses the network.

Your place in each book, your extra folders and the text size are kept in `~/.config/ops_gui/library.json`.

[Squelch](Squelch) and [Together](Together) can search your Kiwix books as part of the local encyclopedia. You choose whether an assistant may.
