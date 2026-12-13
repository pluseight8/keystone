# SPDX-License-Identifier: Apache-2.0 OR MIT
# Local prebuilt binary. Preserve exactly the ELF in the build receipt.
%global debug_package %{nil}
%global __brp_strip %{nil}
%global __brp_strip_static_archive %{nil}
%global __brp_strip_comment_note %{nil}
%global __brp_mangle_shebangs %{nil}
%global __brp_python_bytecompile %{nil}
%global _build_id_links none
Name: keystone-scope
Version: %{knp_version}
Release: %{knp_release}%{?dist}
Summary: Keystone Alpha network participant and protected application launcher
License: Apache-2.0 OR MIT
URL: https://github.com/pluseight8/keystone
Source0: payload.tar
ExclusiveArch: x86_64
Requires: python3 >= 3.12
Requires: python3-gobject-base, gobject-introspection, gtk4, libadwaita
Requires: iproute, iproute-tc, nftables, util-linux, util-linux-core
Recommends: NetworkManager-libnm
Recommends: passt

%description
Join local Keystone participants or launch a new application in a private
dual-stack network namespace.
Includes the user interface and worker. No system service or host policy.

%install
install -d %{buildroot}
tar -xf %{SOURCE0} -C %{buildroot}

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/org.keystone.Network.Scope.desktop

%files
%{_bindir}/keystone-node
%{_bindir}/keystone-scope
%{_bindir}/keystone-scope-profile
%{_prefix}/lib/keystone-scope
%{_datadir}/applications/org.keystone.Network.Scope.desktop
%{_datadir}/keystone-scope
%license %{_datadir}/licenses/keystone-scope
