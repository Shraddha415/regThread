SYNTHETIC. Reddit's robots.txt disallows all automated access (V11), so `reddit_*` sources are `enabled: false` and
nothing was fetched. The `<author>` elements are deliberately present so a test can prove they are never stored.

The `<content>` has the shape of a real Reddit Atom entry: the post body followed by "submitted by /u/NAME [link]
[comments]". The author's handle therefore sits inside the content as well as in `<author>`, and must be removed from
both the stored excerpt and what the model is shown.
