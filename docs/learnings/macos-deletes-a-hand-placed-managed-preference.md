# macOS Deletes a Hand-Placed Managed Preference

## Problem

Vivaldi on a Mac opened without its five force-installed extensions. The policy that
installs them was a plist written with `sudo install` to
`/Library/Managed Preferences/com.vivaldi.Vivaldi.plist`. Every apply found the file
gone and wrote it again. The run log showed `"verdict":"missing"` on each of three
applies over a day. `Default/Secure Preferences` kept an empty `{}` entry for each
extension ID. Chromium leaves that entry after policy removes an extension.

## Root Cause

ManagedClient owns `/Library/Managed Preferences`. It composites the directory from the
installed configuration profiles, and deletes any file that no profile wrote. Two events
triggered that pass here:

- Installing a profile. The plist vanished within the hour after the *Background item
  alerts off* user profile was installed.
- Logging in. The unified log shows `MCX composite` at 11:49:08. Vivaldi was restored
  one second later and started without the policy. Chromium then uninstalled every
  extension that the forcelist had installed.

The comment on the old row held that only the per-user subdirectory was rebuilt. The
device-scope top level is rebuilt too.

## Solution

Deliver the policy as a configuration profile. The `vivaldi-extensions-profile` step
writes a System-scope profile with a `com.apple.ManagedClient.preferences` payload. That
payload marks each key `Forced`. Chromium treats a value as mandatory only when
`CFPreferencesAppValueIsForced` says so.

macOS removed `profiles install` in Big Sur. So the step opens the file and the Device
Management pane. A person then chooses Install. Quit and reopen Vivaldi afterwards: a
running Vivaldi keeps the policy it read at start.

## Key Learnings

- A file in `/Library/Managed Preferences` lasts only while a profile owns it. Nothing
  reports the deletion, so the symptom shows up later, in the app that read it.
- `system_profiler SPConfigurationProfileDataType -json` lists installed profiles of every
  scope without root.
- The JXA call `$.CFPreferencesAppValueIsForced($("ExtensionInstallForcelist"), $("com.vivaldi.Vivaldi"))`
  shows whether macOS hands the key to apps as mandatory.
