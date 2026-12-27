#!/bin/sh
# Starts a hook as launch.py does, with the same arguments, but asks the fast program (fast/, installed by
# fast_install.py) first when there is one. Only its exit code 42 means "answered: nothing to say". Whatever
# else happens to it, Python gets the whole input and answers.
root=${0%/scripts/hook.sh}
input=$(cat)
if [ -x "$root/fast/nonslop-hook" ]; then
	printf '%s' "$input" | "$root/fast/nonslop-hook" hook "$root" "$@" >/dev/null 2>&1
	[ $? = 42 ] && exit 0
fi
printf '%s' "$input" | python3 "$root/scripts/launch.py" "$@"
