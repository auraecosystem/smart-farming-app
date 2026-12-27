git ls-remote https://github.com/auraecosystem/smart-farming-app.git
gh repo view auraecosystem/smart-farming-app --json name,isPrivate,defaultBranchRef,primaryLanguage,pushedAt
git clone --depth=1 https://github.com/auraecosystem/smart-farming-app.git
cd smart-farming-app && find . -maxdepth 3 -not -path '*/.*'
