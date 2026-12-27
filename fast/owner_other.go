//go:build !unix

package main

// Paths, drives and owners differ here, so every call goes to the Python program (main.go).

func deviceOf(string) uint64 { giveUp("not Unix"); return 0 }
func ours(string) bool       { return false }

const pythonOnly = true
