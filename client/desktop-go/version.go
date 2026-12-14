package main

// Set at build time by build.mjs:
//
//	-X main.version=<client/package.json version>
//	-X main.defaultServer=<server URL>   (optional; lite.DefaultServerURL otherwise)
var (
	version       = "dev"
	defaultServer = ""
)
