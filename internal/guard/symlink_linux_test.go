package guard

import (
	"errors"
	"io/fs"
	"path/filepath"
	"syscall"
	"testing"
)

// listed returns how often call reads the list of a folder below root.
func listed(t *testing.T, root string, call func()) int {
	t.Helper()
	watch, err := syscall.InotifyInit1(syscall.IN_NONBLOCK)
	if err != nil {
		t.Fatal(err)
	}
	defer syscall.Close(watch)
	err = filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
		if err == nil && entry.IsDir() {
			_, err = syscall.InotifyAddWatch(watch, path, syscall.IN_ACCESS|syscall.IN_ONLYDIR)
		}
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	events := make([]byte, 1<<20)
	for err == nil { // those of the walk itself
		_, err = syscall.Read(watch, events)
	}
	call()
	size, err := syscall.Read(watch, events)
	if err != nil && !errors.Is(err, syscall.EAGAIN) {
		t.Fatal(err)
	}
	found := 0
	for at := 0; at < size; { // wd, mask, cookie and the length of the name that follows, of 4 bytes each
		mask := uint32(events[at+4]) | uint32(events[at+5])<<8 | uint32(events[at+6])<<16 | uint32(events[at+7])<<24
		if mask&syscall.IN_ISDIR != 0 {
			found++
		}
		at += syscall.SizeofInotifyEvent + int(events[at+12]) + int(events[at+13])<<8
	}
	return found
}

// Only a deletion whose paths are hidden needs a search of the project.
func TestPlainDeletionListsNoFolder(t *testing.T) {
	main, _ := laid(t)
	for command, lists := range map[string]bool{"ls": false, "rm a": false, "rm dir/sub/a": false, "ls *": false, "rm -r \"$D\"": true} {
		got := listed(t, main, func() {
			if got := bashAt(main, command); got != "" {
				t.Errorf("%s: %q", command, got)
			}
		})
		if got > 0 != lists {
			t.Errorf("%s: %d lists of a folder read, want some: %v", command, got, lists)
		}
	}
}
