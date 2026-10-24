# Notices

The root bootstrap helper is original project code adapted from the public
archive-root implementation and the capability/private-namespace route credited
there to motodrizzle:

<https://github.com/chris-ritsen/samsung-tv-root>

Upstream revision: `bcd6b2ce91d6b3e5bb99b7418b95c82662ac6653`.
That work was released into the public domain under the Unlicense. The complete
notice is included as `frame_debloat/licenses/ArchiveRoot-UNLICENSE.txt`.

The local Home patcher includes Mono.Cecil 0.11.6, distributed under the MIT
License. Its complete copyright and permission notice is included as
`frame_debloat/licenses/Mono.Cecil-LICENSE.txt`.

No Samsung firmware, application assembly, certificate, private key or saved
television database is included. The Home patcher reads the exact assemblies
from the owner's compatible television and refuses unknown hashes.

The Frame Home surface plugin, `ViewPluginPageFrameSurface.dll`, is built from
the project's source and distributed under this project's MIT License. Its
gallery artwork and Live TV image are project-owned assets distributed under
the same license. The plugin's eleven Samsung/Tizen compile-time reference
assemblies and its debug symbols are not distributed. Compatible reference
assemblies must come from the owner's television when rebuilding the plugin.
