// HANNAH's starting rules. They look for techniques, not for particular malware families.
// A rule's `severity` meta (low, medium, high) sets how much a match counts.

rule office_remote_template
{
    meta:
        description = "An Office document that loads a template or object from the internet"
        severity = "high"
    strings:
        $external = "TargetMode=\"External\"" ascii
        $template = "attachedTemplate" ascii
        $object = "oleObject" ascii
    condition:
        $external and ($template or $object)
}

rule script_download_and_run
{
    meta:
        description = "A script that downloads something and runs it"
        severity = "high"
    strings:
        $ps1 = /powershell(\.exe)?[^\n]{0,80}-(e|en|enc|encodedcommand)\s+[A-Za-z0-9+\/=]{40,}/ nocase
        $ps2 = /(iwr|invoke-webrequest|downloadstring|downloadfile|net\.webclient)[^\n]{0,200}(iex|invoke-expression|start-process)/ nocase
        $mshta = /mshta(\.exe)?\s+["']?https?:\/\// nocase
        $certutil = /certutil(\.exe)?\s+[^\n]{0,40}-urlcache[^\n]{0,40}-f/ nocase
        $curl = /(curl|wget)\s+[^\n]{0,200}\|\s*(ba)?sh\b/ nocase
    condition:
        any of them
}

rule html_credential_page
{
    meta:
        description = "A web page that asks for a password and sends it elsewhere"
        severity = "medium"
    strings:
        $password = /type\s*=\s*["']?password/ nocase
        $action = /action\s*=\s*["']?https?:\/\// nocase
        $post = /fetch\s*\(|XMLHttpRequest|\.ajax\s*\(/ nocase
    condition:
        $password and ($action or $post)
}

rule html_smuggling
{
    meta:
        description = "A page that builds a file in the browser and saves it"
        severity = "high"
    strings:
        $blob = "new Blob(" ascii nocase
        $save1 = "msSaveOrOpenBlob" ascii nocase
        $save2 = /\.download\s*=/ ascii
        $decode = /atob\s*\(/ ascii
    condition:
        $blob and $decode and ($save1 or $save2)
}
