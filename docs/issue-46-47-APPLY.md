# Apply Issues #46 / #47 patch

**Baseline:** `dev` @ `d768fcf` (PR #98 / Issue #58 merged)

## Download

```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/kennethvelasco-dev/curator-class-forum/chore/issue-46-47-patch-delivery/issue-46-47-integrated.patch" -OutFile .\issue-46-47-integrated.patch
```

## Apply on a feature branch based on current dev

```powershell
git fetch origin
git checkout -B feature/issues-46-47 origin/dev
git apply --check .\issue-46-47-integrated.patch
git apply .\issue-46-47-integrated.patch
python manage.py check
python manage.py test apps.moderation.tests
```

Do not mix this apply with unrelated local changes (`apps/accounts/views.py`, untracked zip/patch files). Stash or isolate those first.
