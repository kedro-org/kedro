# Security policy

For Kedro's trust boundaries, user responsibilities, and what counts as a framework vulnerability, see the [Kedro security model](https://docs.kedro.org/en/stable/about/security_model/).

Kedro and its community take security bugs seriously. We appreciate efforts to improve the security of all Kedro products
and follow the [GitHub coordinated disclosure of security vulnerabilities](https://docs.github.com/en/code-security/security-advisories/about-coordinated-disclosure-of-security-vulnerabilities#about-reporting-and-disclosing-vulnerabilities-in-projects-on-github)
for responsible disclosure and prompt mitigation. We are committed to working with security researchers to
resolve the vulnerabilities they discover.

## Supported versions

The latest versions of [Kedro](https://github.com/kedro-org/kedro), [Kedro-Viz](https://github.com/kedro-org/kedro-viz/), [Kedro Starters](https://github.com/kedro-org/kedro-starters), [Kedro Skills](https://github.com/kedro-org/kedro-skills) and the [Kedro plugins](https://github.com/kedro-org/kedro-plugins) have continued support. Any critical vulnerability will be fixed and a release will be done for the affected project as soon as possible.

## Reporting a vulnerability

**Please do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.**

To report a security vulnerability in [Kedro](https://github.com/kedro-org/kedro), [Kedro-Viz](https://github.com/kedro-org/kedro-viz/), [Kedro Starters](https://github.com/kedro-org/kedro-starters), [Kedro Skills](https://github.com/kedro-org/kedro-skills) or any of the official [Kedro plugins](https://github.com/kedro-org/kedro-plugins), use GitHub's [private vulnerability reporting](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately):

1. Go to the **Security and quality** tab of the affected repository.
2. Click **Report a vulnerability**.
3. Complete the form and click **Submit report**.

Direct links to the reporting form for each repository:

* [Kedro](https://github.com/kedro-org/kedro/security/advisories/new)
* [Kedro-Viz](https://github.com/kedro-org/kedro-viz/security/advisories/new)
* [Kedro Starters](https://github.com/kedro-org/kedro-starters/security/advisories/new)
* [Kedro Skills](https://github.com/kedro-org/kedro-skills/security/advisories/new)
* [Kedro plugins](https://github.com/kedro-org/kedro-plugins/security/advisories/new)

Please include, at a minimum:

* The affected project and version(s).
* Detailed information about the security vulnerability and its potential impact.
* Evidence that supports the relevance of the finding, and reproducibility instructions (such as a proof of concept) for independent confirmation.

Your report is visible only to the Kedro maintainers and you. You will be added as a collaborator and credited on the resulting advisory.

If you are unable to use GitHub's private vulnerability reporting, email the Kedro Technical Steering Committee at [kedro-tsc@lists.lfaidata.foundation](mailto:kedro-tsc@lists.lfaidata.foundation) with the same details. Do not include vulnerability details in any public issue.

### What happens next

A Kedro maintainer will review the report and, after validating it:

* Acknowledge the report.
* Confirm the issue and its severity in the private advisory.
* Work with you in private to prepare and test a fix.
* Release the fix and publish the security advisory (requesting a CVE where appropriate), crediting you unless you prefer otherwise.

All discussion and fix development take place in the private advisory until the fix has been released and the vulnerability is publicly disclosed.

## CRA stewardship

LF AI & Data is supported under the Linux Foundation CRA stewardship framework. The LF AI & Data Foundation’s CRA steward is The Linux Foundation and its policy is available at https://www.linuxfoundation.org/security. Most of the individual LF AI projects report up to the parent LF Projects, LLC but this can be checked on a per project basis in LFX PCC (see Operations->Project Definition->Legal Details - or ask at support@linuxfoundation.org)
