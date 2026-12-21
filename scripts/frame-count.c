#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_FRAME (16u * 1024u * 1024u)

static int varint(const unsigned char *b, size_t len, size_t *pos, uint64_t *out)
{
	uint64_t value = 0;
	int shift = 0;

	while (*pos < len && shift < 64) {
		unsigned char c = b[(*pos)++];
		value |= (uint64_t)(c & 0x7f) << shift;
		if (c < 0x80) {
			*out = value;
			return 0;
		}
		shift += 7;
	}
	return -1;
}

static int next_field(const unsigned char *b, size_t len, size_t *pos, uint32_t *field, uint64_t *number, const unsigned char **data, size_t *size)
{
	uint64_t key, length;

	if (varint(b, len, pos, &key) != 0)
		return -1;
	*field = (uint32_t)(key >> 3);
	*data = NULL;
	*size = 0;
	switch (key & 7) {
	case 0:
		return varint(b, len, pos, number);
	case 1:
		if (len - *pos < 8)
			return -1;
		*pos += 8;
		return 0;
	case 2:
		if (varint(b, len, pos, &length) != 0 || length > len - *pos)
			return -1;
		*data = b + *pos;
		*size = (size_t)length;
		*pos += (size_t)length;
		return 0;
	case 5:
		if (len - *pos < 4)
			return -1;
		*pos += 4;
		return 0;
	default:
		return -1;
	}
}

static int is_address(const unsigned char *s, size_t n)
{
	size_t i;
	int dots = 0, colon = 0, digits = 0;

	if (n == 0 || n > 21)
		return 0;
	for (i = 0; i < n; i++) {
		if (s[i] >= '0' && s[i] <= '9') {
			digits++;
		} else if (s[i] == '.' && !colon && digits) {
			dots++;
			digits = 0;
		} else if (s[i] == ':' && !colon && dots == 3 && digits) {
			colon = 1;
			digits = 0;
		} else {
			return 0;
		}
	}
	return colon && digits > 0 && digits <= 5;
}

static void write_name(FILE *out, const unsigned char *s, size_t n)
{
	char buf[512];
	size_t i, o = 0, start, end, chars = 0, cut;

	for (i = 0; i < n && o < sizeof buf - 1; i++) {
		if (s[i] == '^' && i + 1 < n && s[i + 1] >= '0' && s[i + 1] <= '9') {
			i++;
			continue;
		}
		buf[o++] = (s[i] < 0x20 || s[i] == 0x7f) ? ' ' : (char)s[i];
	}
	start = 0;
	while (start < o && buf[start] == ' ')
		start++;
	end = o;
	while (end > start && buf[end - 1] == ' ')
		end--;
	cut = end;
	for (i = start; i < end; i++) {
		if (((unsigned char)buf[i] & 0xc0) != 0x80) {
			if (chars == 100) {
				cut = i;
				break;
			}
			chars++;
		}
	}
	while (cut > start && buf[cut - 1] == ' ')
		cut--;
	fwrite(buf + start, 1, cut - start, out);
}

static void list_server(const unsigned char *frame, size_t len, FILE *addresses, FILE *details)
{
	size_t pos = 0, dpos, size, name_size = 0, address_size = 0;
	const unsigned char *data, *server = NULL, *name = NULL, *address = NULL;
	size_t server_size = 0;
	uint32_t field;
	uint64_t number, max = 0;
	int have_max = 0;

	while (pos < len) {
		if (next_field(frame, len, &pos, &field, &number, &data, &size) != 0)
			return;
		if (field == 2 && data) {
			server = data;
			server_size = size;
		}
	}
	if (!server)
		return;
	dpos = 0;
	while (dpos < server_size) {
		if (next_field(server, server_size, &dpos, &field, &number, &data, &size) != 0)
			return;
		if (field == 1 && !data) {
			max = number;
			have_max = 1;
		} else if (field == 4 && data) {
			name = data;
			name_size = size;
		} else if (field == 18 && data && !address && is_address(data, size)) {
			address = data;
			address_size = size;
		}
	}
	if (!address)
		return;
	fwrite(address, 1, address_size, addresses);
	fputc('\n', addresses);
	if (details) {
		fwrite(address, 1, address_size, details);
		fputc('\t', details);
		if (name)
			write_name(details, name, name_size);
		fputc('\t', details);
		if (have_max)
			fprintf(details, "%llu", (unsigned long long)max);
		fputs("\t\t\n", details);
	}
}

int main(int argc, char **argv)
{
	unsigned char head[4];
	unsigned char *frame = NULL;
	unsigned long count = 0;
	size_t got;
	FILE *addresses = NULL, *details = NULL;

	if (argc > 1 && argv[1][0]) {
		addresses = fopen(argv[1], "w");
		if (!addresses)
			return 1;
		if (argc > 2 && argv[2][0]) {
			details = fopen(argv[2], "w");
			if (!details)
				return 1;
		}
	}
	while ((got = fread(head, 1, sizeof head, stdin)) == sizeof head) {
		uint32_t left = (uint32_t)head[0] | (uint32_t)head[1] << 8 | (uint32_t)head[2] << 16 | (uint32_t)head[3] << 24;
		unsigned char *grown;

		if (left == 0 || left > MAX_FRAME)
			return 1;
		grown = realloc(frame, left);
		if (!grown)
			return 1;
		frame = grown;
		if (fread(frame, 1, left, stdin) != left)
			return 1;
		if (addresses)
			list_server(frame, left, addresses, details);
		count++;
	}
	free(frame);
	if (addresses && fclose(addresses) != 0)
		return 1;
	if (details && fclose(details) != 0)
		return 1;
	if (got != 0 || count == 0)
		return 1;
	printf("%lu\n", count);
	return 0;
}
