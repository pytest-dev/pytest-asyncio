========
Fixtures
========

.. warning::

   All unused port fixtures (``unused_tcp_port``, ``unused_tcp_port_factory``,
   ``unused_udp_port``, and ``unused_udp_port_factory``) are deprecated. Binding a
   temporary socket to port ``0`` and closing it before returning the port number leaves
   a window in which another process can claim that port before the test server starts.

   Instead, let the server or socket under test bind directly to port ``0`` so the
   operating system keeps the port reserved, then query the assigned port from the bound
   socket:

   .. code-block:: python

      import asyncio


      async def test_tcp_server():
          async def handle_client(reader, writer):
              writer.close()

          server = await asyncio.start_server(handle_client, host="127.0.0.1", port=0)
          _port = server.sockets[0].getsockname()[1]
          ...
          server.close()
          await server.wait_closed()


      async def test_udp_endpoint():
          loop = asyncio.get_running_loop()
          transport, _ = await loop.create_datagram_endpoint(
              asyncio.DatagramProtocol,
              local_addr=("127.0.0.1", 0),
          )
          _port = transport.get_extra_info("sockname")[1]
          ...
          transport.close()

unused_tcp_port
===============
.. deprecated:: 2.0.0
   Use a server or socket bound directly to port ``0`` and read back its assigned port
   instead.

Finds and yields a single unused TCP port on the localhost interface.
Useful for binding temporary test servers.

unused_tcp_port_factory
=======================
.. deprecated:: 2.0.0
   Use servers or sockets bound directly to port ``0`` and read back their assigned
   ports instead.

A callable which returns a different unused TCP port each invocation.
Useful when several unused TCP ports are required in a test.

.. code-block:: python

    def a_test(unused_tcp_port_factory):
        _port1, _port2 = unused_tcp_port_factory(), unused_tcp_port_factory()

unused_udp_port and unused_udp_port_factory
===========================================
.. deprecated:: 2.0.0
   Use a socket bound directly to port ``0`` and read back its assigned port instead.

Works just like their TCP counterparts but returns unused UDP ports.
