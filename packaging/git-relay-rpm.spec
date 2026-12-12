Name:           git-relay
Version:        @VERSION@
Release:        1
Summary:        Clone and synchronize Git repositories through SSH
License:        LicenseRef-NotDeclared
URL:            https://github.com/sunbines/git-relay
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3 >= 3.9
BuildRequires:  gzip
Requires:       python3 >= 3.9
Requires:       git
Requires:       openssh-clients
Recommends:     python3-paramiko
Recommends:     python3-tkinter

%description
Use an SSH relay to clone repositories and synchronize Git objects with an
upstream server. Includes the command line client and its Unix manual.

%prep
%setup -q

%install
sh packaging/stage-linux.sh "$PWD" "%{buildroot}"

%check
python3 -m unittest discover -s test -v

%files
/usr/bin/git-relay
/usr/lib/git-relay/
%dir /etc/git-relay
%config(noreplace) /etc/git-relay/git-relay.toml
%doc /usr/share/doc/git-relay/
/usr/share/man/man1/git-relay.1*
