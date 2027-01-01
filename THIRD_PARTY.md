# Third-party material

The Go code reads TOML with `github.com/BurntSushi/toml` v1.6.0, copyright its authors, under the MIT
licence. Its unmodified source is in `vendor/github.com/BurntSushi/toml/`, with the licence in the file
`COPYING` there.

Ideas, not text, were taken from the MIT-licensed open-gsd projects (`gsd-core`, `gsd-pi`, `gsd-path`,
`gsd-spec-build-loop`, `gsd-test-runner`): reading commands as argv instead of matching text, verdicts
pinned to a commit, bounded review rounds, verification independent of the builder, and the reviewer's
"guards against nothing" check, which gsd-core in turn adapted from `l-gevity/l-gevity-skills` (MIT). No
file or passage of theirs was copied.

Everything else, including `tools/slopstop/`, is the repository owner's own work, licensed under MIT OR
Apache-2.0 (`LICENSE-MIT`, `LICENSE-APACHE`).
