CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra -std=c11

all: gem

gem: gem.c
	$(CC) $(CFLAGS) -o gem gem.c

clean:
	rm -f gem gem.exe
