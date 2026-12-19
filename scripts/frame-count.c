#include <stdint.h>
#include <stdio.h>

int main(void)
{
	unsigned char head[4];
	unsigned char chunk[65536];
	unsigned long count = 0;
	size_t got;

	while ((got = fread(head, 1, sizeof head, stdin)) == sizeof head) {
		uint32_t left = (uint32_t)head[0] | (uint32_t)head[1] << 8 | (uint32_t)head[2] << 16 | (uint32_t)head[3] << 24;
		if (left == 0)
			return 1;
		while (left > 0) {
			size_t want = left < sizeof chunk ? left : sizeof chunk;
			if (fread(chunk, 1, want, stdin) != want)
				return 1;
			left -= (uint32_t)want;
		}
		count++;
	}
	if (got != 0 || count == 0)
		return 1;
	printf("%lu\n", count);
	return 0;
}
