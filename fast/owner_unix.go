//go:build unix

package main

import (
	"os"
	"syscall"
)

func statOf(p string) *syscall.Stat_t {
	info, err := os.Stat(p)
	if err != nil {
		giveUp("cannot look at " + p)
	}
	return info.Sys().(*syscall.Stat_t)
}

func deviceOf(p string) uint64 { return uint64(statOf(p).Dev) }

// ours says whether git trusts p's owner without a safe.directory setting.
func ours(p string) bool { return int(statOf(p).Uid) == os.Geteuid() }

const pythonOnly = false
